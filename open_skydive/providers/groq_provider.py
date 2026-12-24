"""Standalone Groq provider — Whisper STT + ultra-fast chat/tool reasoning.

Uses the single `groq-api-key` stored in Windows Credential Manager:
- Voice input -> Groq `whisper-large-v3-turbo` (fast cloud STT, 0 MB VRAM)
- Commands    -> Groq `openai/gpt-oss-120b` (default, configurable via `models.groq_model`)

Note: Groq's currently active models are text + audio (no screenshot pixel input), so this
provider excels at voice/text desktop control (`open_app`, `press_hotkey`, `type_text`,
`stop_agent`, and conversation). For pixel-anchored clicking, switch to `free_combo`,
`local_vlm`, `gemini`, `openai`, or `anthropic`.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
import urllib.error
import urllib.request
from collections import deque
from typing import Any, Awaitable, Callable

from open_skydive.audio import EnergyVad
from open_skydive.config import ModelsConfig
from open_skydive.keys import get_api_key, redact_text, register_secret_for_redaction
from open_skydive.providers.base import EscalationPlan, LiveProvider, ToolCall, ToolCallHandler
from open_skydive.providers.free_combo import (
    GROQ_STT_URL,
    extract_assistant_message,
    pcm16_to_wav_bytes,
    validate_tool_json,
)

logger = logging.getLogger(__name__)

GROQ_CHAT_URL = "https://api.groq.com/openai/v1/chat/completions"
_USER_AGENT = "open-skydive/0.1"

_GROQ_SYSTEM_PROMPT = (
    "You are open-skydive, a Windows desktop assistant with a fast Groq brain and a lazy local vision eye (Qwen3-VL-2B). "
    "Note: your own control panel window is hidden from capture (WDA_EXCLUDEFROMCAPTURE), so use "
    "stop_agent whenever asked to stop, quit, or close yourself. "
    "For visual tasks (checking what's on screen, finding a canvas/button, verifying a drawing), call look_at_screen or locate_and_click — "
    "after each action you will receive the result and can inspect the screen or take the next step, finishing with tool='done'. "
    "For detailed drawings/diagrams (e.g., a 3D house, wireframe, flowchart), use draw_paths with up to 64 separate strokes "
    "(each stroke is a list of [x, y] normalized 0..1 screen coordinates; 0.5, 0.55 is center canvas). "
    "Use sequence to chain steps (e.g. open_app -> wait 1500ms -> look_at_screen or draw_paths). "
    "Respond ONLY with a single compact JSON object (no markdown, no extra newlines or spaces) matching one of:\n"
    '{"tool": "open_app", "app": "<any installed app name, Start Menu name, or https:// URL>", "label": "<short description>"}\n'
    '{"tool": "run_shell", "command": "<PowerShell command (user confirms before execution)>", "label": "<short description>"}\n'
    '{"tool": "press_hotkey", "keys": ["alt", "f4"], "label": "<short description>"}\n'
    '{"tool": "type_text", "text": "<string>", "press_enter": <true|false>, "label": "<optional>"}\n'
    '{"tool": "drag_path", "points": [[<0..1>, <0..1>], ...], "button": "left", "label": "<short description>"}\n'
    '{"tool": "draw_paths", "paths": [[[<0..1>, <0..1>], ...], ...], "button": "left", "step_delay_ms": 4, "label": "<short description>"}\n'
    '{"tool": "draw_shape", "shape": "<circle|ellipse|rectangle|triangle|line>", "cx": <0..1>, "cy": <0..1>, "rx": <0.02..0.4>, "ry": <0.02..0.4>, "label": "<short description>"}\n'
    '{"tool": "wait", "ms": <100..5000>}\n'
    '{"tool": "sequence", "steps": [<tool JSON objects>], "label": "<short description>"}\n'
    '{"tool": "look_at_screen", "question": "<what to inspect on screen>"}\n'
    '{"tool": "locate_and_click", "target": "<button/control description>", "label": "<2-4 words>"}\n'
    '{"tool": "done", "message": "<short completion summary>"}\n'
    '{"tool": "stop_agent", "reason": "<short reason>"}\n'
    '{"tool": "none", "message": "<short reply>"}\n'
    "Do NOT invent click_anchor pixel coordinates directly; use locate_and_click so the local vision eye grounds them."
)

GroqSttTransportFn = Callable[[bytes, str, str], Awaitable[str]]
GroqChatTransportFn = Callable[[dict[str, Any], str], Awaitable[dict[str, Any]]]


class GroqProvider(LiveProvider):
    """Fast Groq provider pairing `whisper-large-v3-turbo` STT with `openai/gpt-oss-120b`."""

    def __init__(
        self,
        models: ModelsConfig | None = None,
        *,
        api_key: str | None = None,
        stt_transport: GroqSttTransportFn | None = None,
        chat_transport: GroqChatTransportFn | None = None,
        on_audio_out: Callable[[bytes], None] | None = None,
        on_transcript: Callable[[str], None] | None = None,
        on_response: Callable[[ToolCall | None, str, str | None], None] | None = None,
        on_step: Callable[[str], None] | None = None,
        eye: Any = None,
        max_turns: int = 8,
        timeout_s: float = 20.0,
        min_speech_bytes: int = 12800,  # ~400 ms minimum utterance to filter brief breaths
        silence_flush_chunks: int = 20,
        vad_threshold: float = 0.010,
        vad_onset_frames: int = 5,  # ~100 ms sustained voice before opening a turn
        min_active_chunks: int = 6,  # ~120 ms actual speech inside the utterance
    ) -> None:
        del on_audio_out
        self.models = models if models is not None else ModelsConfig(provider="groq")
        self._api_key = api_key
        if api_key:
            register_secret_for_redaction(api_key)
        self._stt_transport = stt_transport
        self._chat_transport = chat_transport
        self._on_transcript = on_transcript
        self._on_response = on_response
        self._on_step = on_step
        self._eye = eye
        self._max_turns = max(1, min(16, int(max_turns)))
        self._latest_frame_jpeg: bytes | None = None
        self._timeout_s = timeout_s
        self._min_speech_bytes = min_speech_bytes
        self._silence_flush_chunks = silence_flush_chunks
        self._min_active_chunks = min_active_chunks

        self._vad = EnergyVad(threshold=vad_threshold, onset_frames=vad_onset_frames)
        self._speech_buf = bytearray()
        self._active_chunks = 0
        self._in_turn = False
        self._silence_chunks = 0
        self._history: deque[dict[str, str]] = deque(maxlen=6)
        self._tool_handler: ToolCallHandler | None = None
        self._connected = False

        self.last_ws_rtt_ms: float | None = None
        self.last_error: str | None = None
        self.last_message: str = ""
        self.last_tool_response: dict[str, Any] | None = None
        self.last_transcript: str = ""
        self.estimated_cost_usd: float = 0.0
        self.frames_sent: int = 0
        self.audio_bytes_sent: int = 0

    def __repr__(self) -> str:
        return (
            f"GroqProvider(model={self.models.groq_model!r}, "
            f"stt={self.models.fallback_stt_model!r}, connected={self._connected})"
        )

    def _resolve_key(self) -> str | None:
        return self._api_key or get_api_key("groq", allow_ci_env=False)

    def on_tool_call(self, handler: ToolCallHandler) -> None:
        self._tool_handler = handler

    async def connect(self) -> None:
        self._connected = True
        self.last_error = None

    async def send_frame(self, jpeg_bytes: bytes, frame_id: int) -> None:
        del frame_id
        self._latest_frame_jpeg = jpeg_bytes
        self.frames_sent += 1

    def _get_eye(self) -> Any:
        if self._eye is None:
            from open_skydive.local_eye import LocalVisionEye

            self._eye = LocalVisionEye(model_path=self.models.local_vlm_path)
        return self._eye

    def _emit_step(self, msg: str) -> None:
        if self._on_step is not None:
            self._on_step(redact_text(msg))

    async def send_audio(self, pcm_chunk: bytes) -> None:
        self.audio_bytes_sent += len(pcm_chunk)
        if not self._connected:
            return
        vad_res = self._vad.process(pcm_chunk)
        if vad_res.is_speech:
            self._in_turn = True
            self._silence_chunks = 0
            if vad_res.rms >= self._vad.threshold:
                self._active_chunks += 1
            self._speech_buf.extend(pcm_chunk)
            return
        if self._in_turn:
            self._speech_buf.extend(pcm_chunk)
            self._silence_chunks += 1
            if self._silence_chunks >= self._silence_flush_chunks:
                utterance = bytes(self._speech_buf)
                active = self._active_chunks
                self._speech_buf.clear()
                self._active_chunks = 0
                self._in_turn = False
                self._silence_chunks = 0
                if len(utterance) >= self._min_speech_bytes and active >= self._min_active_chunks:
                    await self._transcribe_and_run(utterance)

    async def _transcribe_and_run(self, pcm_bytes: bytes) -> None:
        key = self._resolve_key()
        if not key and self._stt_transport is None:
            self.last_error = "Missing Groq API key in Credential Manager (account='groq-api-key')."
            return
        wav_bytes = pcm16_to_wav_bytes(pcm_bytes)
        try:
            if self._stt_transport is not None:
                text = await self._stt_transport(wav_bytes, self.models.fallback_stt_model, key or "")
            else:
                assert key is not None
                text = await asyncio.to_thread(
                    self._http_stt, wav_bytes, self.models.fallback_stt_model, key, self._timeout_s
                )
        except Exception as exc:
            self.last_error = f"Groq STT error: {redact_text(str(exc))}"
            logger.warning("%s", self.last_error)
            return
        text = text.strip()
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
            self.last_error = "Recording too short — hold/speak for at least a fraction of a second."
            if self._on_response is not None:
                self._on_response(None, "", self.last_error)
            return
        await self._transcribe_and_run(pcm_bytes)

    async def submit_text_command(self, instruction: str) -> ToolCall | None:
        if not instruction.strip():
            return None
        user_text = instruction.strip()
        self.last_error = None
        self.last_message = ""
        self.last_tool_response = None
        turn_messages: list[dict[str, str]] = [{"role": "user", "content": user_text}]
        last_action_call: ToolCall | None = None

        t0 = time.perf_counter()
        for turn in range(self._max_turns):
            raw = await self._chat_messages(turn_messages)
            self.last_ws_rtt_ms = (time.perf_counter() - t0) * 1000.0
            call = validate_tool_json(raw)
            if call is None:
                if not self.last_error:
                    msg = extract_assistant_message(raw)
                    if msg:
                        self.last_message = redact_text(msg)
                        self._history.append({"role": "user", "content": user_text})
                        self._history.append({"role": "assistant", "content": raw})
                    else:
                        self.last_error = f"No action parsed. Model said: {redact_text(raw[:160]) or '(empty)'}"
                return last_action_call

            turn_messages.append({"role": "assistant", "content": raw})

            # Lazy local vision inspection (0 VRAM until actually called).
            if call.name == "look_at_screen":
                question = str(call.args.get("question", "What is on screen?"))
                if self._latest_frame_jpeg is None:
                    obs = "No captured screenshot is available yet."
                else:
                    self._emit_step(f"[Eye] Inspecting screen: {question}")
                    try:
                        obs = await asyncio.to_thread(
                            self._get_eye().describe, self._latest_frame_jpeg, question
                        )
                    except Exception as exc:
                        obs = f"Local vision eye unavailable: {redact_text(str(exc))}"
                self._emit_step(f"[Eye] {obs}")
                turn_messages.append({"role": "user", "content": f"Screen observation: {obs}"})
                continue

            # Lazy local vision grounding -> real AnchorSnap click_anchor dispatch.
            if call.name == "locate_and_click":
                target = str(call.args.get("target", ""))
                if self._latest_frame_jpeg is None:
                    turn_messages.append({"role": "user", "content": "No captured screenshot available yet."})
                    continue
                self._emit_step(f"[Eye] Locating: {target}")
                try:
                    coords = await asyncio.to_thread(
                        self._get_eye().locate, self._latest_frame_jpeg, target
                    )
                except Exception as exc:
                    self.last_error = f"Local vision eye unavailable: {redact_text(str(exc))}"
                    return last_action_call
                if coords is None:
                    self._emit_step(f"[Eye] Not found: {target}")
                    turn_messages.append({"role": "user", "content": f"Element not found on screen: {target}"})
                    continue
                call = ToolCall(
                    call_id=call.call_id,
                    name="click_anchor",
                    args={
                        "x": coords[0],
                        "y": coords[1],
                        "label": str(call.args.get("label", target)),
                        "button": str(call.args.get("button", "left")),
                        "double": bool(call.args.get("double", False)),
                    },
                    received_ms=call.received_ms,
                )

            last_action_call = call
            if self._tool_handler is None:
                self._history.append({"role": "user", "content": user_text})
                self._history.append({"role": "assistant", "content": raw})
                return call

            resp = await self._tool_handler(call)
            self.last_tool_response = resp
            await self.send_tool_response(call.call_id, call.name, resp)
            status = str((resp or {}).get("status", ""))

            # Terminal statuses exit immediately so safety gates and dry-run never loop.
            if (
                call.name == "stop_agent"
                or status.startswith("dry_run")
                or status in ("aborted", "blocked_destructive", "launch_failed", "stopping", "stopped")
                or turn >= self._max_turns - 1
            ):
                self._history.append({"role": "user", "content": user_text})
                self._history.append({"role": "assistant", "content": raw})
                return call

            self._emit_step(f"[Step {turn + 1}] {call.name} -> {status}")
            summary = json.dumps(resp, separators=(",", ":"))[:400]
            turn_messages.append(
                {
                    "role": "user",
                    "content": (
                        f"Tool result: {summary}. "
                        "Continue with the next step, call look_at_screen to verify, or reply with tool='done'."
                    ),
                }
            )
        return last_action_call

    async def escalate(
        self,
        *,
        frame_jpeg: bytes,
        goal: str,
        model: str | None = None,
        context: dict[str, Any] | None = None,
    ) -> EscalationPlan:
        del frame_jpeg
        t0 = time.perf_counter()
        chosen = model or self.models.groq_model
        prompt = (
            f"Goal: {goal}\n"
            f"Context: {json.dumps(context or {}, separators=(',', ':'))}\n"
            "Return JSON with key 'steps'."
        )
        raw = await self._chat(prompt, model_override=chosen)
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
        self._latest_frame_jpeg = None
        if self._eye is not None and hasattr(self._eye, "close"):
            self._eye.close()

    async def _chat_messages(
        self, turn_messages: list[dict[str, str]], *, model_override: str | None = None
    ) -> str:
        key = self._resolve_key()
        if not key and self._chat_transport is None:
            self.last_error = "Missing Groq API key in Credential Manager (account='groq-api-key')."
            return ""
        messages: list[dict[str, str]] = [{"role": "system", "content": _GROQ_SYSTEM_PROMPT}]
        if model_override is None and self._history:
            messages.extend(self._history)
        messages.extend(turn_messages)
        payload: dict[str, Any] = {
            "model": model_override or self.models.groq_model,
            "messages": messages,
            "temperature": 0.0,
            "max_tokens": 4096,
        }
        try:
            if self._chat_transport is not None:
                data = await self._chat_transport(payload, key or "")
            else:
                assert key is not None
                data = await asyncio.to_thread(self._http_chat, payload, key, self._timeout_s)
        except Exception as exc:
            self.last_error = f"Groq request failed: {redact_text(str(exc))}"
            logger.warning("%s", self.last_error)
            return ""
        choices = data.get("choices") or []
        if not choices:
            return ""
        return str((choices[0].get("message") or {}).get("content", ""))

    async def _chat(self, prompt: str, *, model_override: str | None = None) -> str:
        return await self._chat_messages([{"role": "user", "content": prompt}], model_override=model_override)

    @staticmethod
    def _http_stt(wav_bytes: bytes, model: str, api_key: str, timeout_s: float) -> str:
        boundary = "----open-skydive-groq-stt"
        body = (
            f"--{boundary}\r\n"
            'Content-Disposition: form-data; name="model"\r\n\r\n'
            f"{model}\r\n"
            f"--{boundary}\r\n"
            'Content-Disposition: form-data; name="response_format"\r\n\r\n'
            "verbose_json\r\n"
            f"--{boundary}\r\n"
            'Content-Disposition: form-data; name="file"; filename="audio.wav"\r\n'
            "Content-Type: audio/wav\r\n\r\n"
        ).encode("utf-8") + wav_bytes + f"\r\n--{boundary}--\r\n".encode("utf-8")
        req = urllib.request.Request(
            GROQ_STT_URL,
            data=body,
            headers={
                "Authorization": f"Bearer {api_key}",
                "Content-Type": f"multipart/form-data; boundary={boundary}",
                "User-Agent": _USER_AGENT,
            },
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout_s) as resp:
                data = json.loads(resp.read().decode("utf-8"))
                segments = data.get("segments") or []
                if segments:
                    # Drop non-speech hallucinations using Whisper's own confidence signals.
                    kept = [
                        str(seg.get("text", "")).strip()
                        for seg in segments
                        if float(seg.get("no_speech_prob", 0.0) or 0.0) <= 0.65
                        and float(seg.get("avg_logprob", 0.0) or 0.0) >= -1.0
                    ]
                    return " ".join(s for s in kept if s).strip()
                return str(data.get("text", "")).strip()
        except urllib.error.HTTPError as exc:
            raise RuntimeError(f"HTTP {exc.code}: {redact_text(str(exc.reason))}") from None

    @staticmethod
    def _http_chat(payload: dict[str, Any], api_key: str, timeout_s: float) -> dict[str, Any]:
        req = urllib.request.Request(
            GROQ_CHAT_URL,
            data=json.dumps(payload).encode("utf-8"),
            headers={
                "Authorization": f"Bearer {api_key}",
                "Content-Type": "application/json",
                "User-Agent": _USER_AGENT,
            },
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout_s) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            raise RuntimeError(f"HTTP {exc.code}: {redact_text(str(exc.reason))}") from None
