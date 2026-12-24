"""Tier-1 free-tier combo provider: local VAD + Groq Whisper STT + OpenRouter :free vision.

Zero billing required (uses free-tier keys stored in Windows Credential Manager):
- service="open-skydive", account="groq-api-key"
- service="open-skydive", account="openrouter-api-key"

Never writes audio recordings, screenshots, or keys to disk.
"""

from __future__ import annotations

import asyncio
import base64
import io
import json
import logging
import time
import urllib.error
import urllib.request
import wave
from typing import Any, Awaitable, Callable

from open_skydive.audio import EnergyVad, SAMPLE_RATE_HZ
from open_skydive.config import ModelsConfig
from open_skydive.keys import get_api_key, redact_text, register_secret_for_redaction
from open_skydive.providers.base import EscalationPlan, LiveProvider, ToolCall, ToolCallHandler

logger = logging.getLogger(__name__)

GROQ_STT_URL = "https://api.groq.com/openai/v1/audio/transcriptions"
OPENROUTER_CHAT_URL = "https://openrouter.ai/api/v1/chat/completions"

SttTransportFn = Callable[[bytes, str, str], Awaitable[str]]
VisionTransportFn = Callable[[dict[str, Any], str], Awaitable[dict[str, Any]]]

_SYSTEM_PROMPT = (
    "You are open-skydive, a Windows desktop assistant operating on 1280x720 screenshots. "
    "Note: your own control panel window is hidden from screen capture (WDA_EXCLUDEFROMCAPTURE), "
    "so use stop_agent when asked to stop, quit, or close yourself. "
    "Respond ONLY with a single JSON object matching one of:\n"
    '{"tool": "click_anchor", "x": <int 0..1279>, "y": <int 0..719>, "label": "<2-4 words>", "window": "<optional>", "button": "left", "double": false}\n'
    '{"tool": "type_text", "text": "<string>", "press_enter": <true|false>, "label": "<optional>"}\n'
    '{"tool": "press_hotkey", "keys": ["alt", "f4"], "label": "<short description>"}\n'
    '{"tool": "open_app", "app": "<any installed app name, Start Menu name, or https:// URL>", "label": "<short description>"}\n'
    '{"tool": "run_shell", "command": "<PowerShell command (user confirms before execution)>", "label": "<short description>"}\n'
    '{"tool": "drag_path", "points": [[<x 0..1>, <y 0..1>], ...], "button": "left", "label": "<short description>"}\n'
    '{"tool": "draw_paths", "paths": [[[<x 0..1>, <y 0..1>], ...], ...], "button": "left", "label": "<short description>"}\n'
    '{"tool": "draw_shape", "shape": "<circle|ellipse|rectangle|triangle|line>", "cx": <0..1>, "cy": <0..1>, "rx": <0.02..0.4>, "ry": <0.02..0.4>, "label": "<short description>"}\n'
    '{"tool": "wait", "ms": <100..5000>}\n'
    '{"tool": "sequence", "steps": [<tool JSON objects>], "label": "<short description>"}\n'
    '{"tool": "look_at_screen", "question": "<what to inspect>"}\n'
    '{"tool": "locate_and_click", "target": "<UI control description>", "label": "<2-4 words>"}\n'
    '{"tool": "stop_agent", "reason": "<short reason>"}\n'
    '{"tool": "none", "message": "<short reply>"}'
)


def pcm16_to_wav_bytes(pcm_bytes: bytes, sample_rate_hz: int = SAMPLE_RATE_HZ) -> bytes:
    """Wrap raw mono int16 PCM in an in-memory WAV container (zero disk writes)."""
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate_hz)
        wf.writeframes(pcm_bytes)
    return buf.getvalue()


def _extract_json_object(raw_text: str) -> dict[str, Any] | None:
    """Parse JSON object even if wrapped in markdown fences or short prose."""
    text = raw_text.strip()
    if not text:
        return None
    if text.startswith("```"):
        lines = [ln for ln in text.splitlines() if not ln.strip().startswith("```")]
        text = "\n".join(lines).strip()
    try:
        parsed = json.loads(text)
        return parsed if isinstance(parsed, dict) else None
    except json.JSONDecodeError:
        pass
    start = text.find("{")
    end = text.rfind("}")
    if start != -1 and end > start:
        try:
            parsed = json.loads(text[start : end + 1])
            return parsed if isinstance(parsed, dict) else None
        except json.JSONDecodeError:
            return None
    return None


def extract_assistant_message(raw_text: str) -> str | None:
    """Return the assistant's reply text when the model returns tool=='none' or 'done'."""
    obj = _extract_json_object(raw_text)
    if obj is None or obj.get("tool") not in ("none", "done"):
        return None
    msg = obj.get("message") or obj.get("reply") or obj.get("text")
    if isinstance(msg, str) and msg.strip():
        return msg.strip()
    return None


def _validate_tool_obj(obj: dict[str, Any], *, _depth: int = 0) -> ToolCall | None:
    tool = obj.get("tool")
    if tool in ("click_anchor", "click"):
        try:
            x = int(obj["x"])
            y = int(obj["y"])
        except (KeyError, TypeError, ValueError):
            return None
        if not (0 <= x <= 4096 and 0 <= y <= 4096):
            return None
        label = str(obj.get("label", "")).strip()
        if not label:
            return None
        return ToolCall(
            call_id=f"free-{int(time.monotonic() * 1000)}",
            name="click_anchor",
            args={
                "x": x,
                "y": y,
                "label": label,
                "window": str(obj.get("window", "")),
                "button": str(obj.get("button", "left")),
                "double": bool(obj.get("double", False)),
            },
            received_ms=time.perf_counter() * 1000.0,
        )
    if tool == "type_text":
        val = obj.get("text")
        if not isinstance(val, str) or not val:
            return None
        return ToolCall(
            call_id=f"free-{int(time.monotonic() * 1000)}",
            name="type_text",
            args={
                "text": val,
                "press_enter": bool(obj.get("press_enter", False)),
                "label": str(obj.get("label", "")),
            },
            received_ms=time.perf_counter() * 1000.0,
        )
    if tool in ("press_hotkey", "hotkey"):
        raw_keys = obj.get("keys")
        if isinstance(raw_keys, str):
            keys = [k.strip().lower() for k in raw_keys.replace("-", "+").split("+") if k.strip()]
        elif isinstance(raw_keys, list):
            keys = [str(k).strip().lower() for k in raw_keys if str(k).strip()]
        else:
            return None
        if not (1 <= len(keys) <= 6):
            return None
        return ToolCall(
            call_id=f"free-{int(time.monotonic() * 1000)}",
            name="press_hotkey",
            args={"keys": keys, "label": str(obj.get("label", "+".join(keys)))},
            received_ms=time.perf_counter() * 1000.0,
        )
    if tool in ("open_app", "launch_app"):
        app = str(obj.get("app") or obj.get("name") or obj.get("url") or "").strip()
        if not app:
            return None
        return ToolCall(
            call_id=f"free-{int(time.monotonic() * 1000)}",
            name="open_app",
            args={"app": app, "label": str(obj.get("label", app))},
            received_ms=time.perf_counter() * 1000.0,
        )
    if tool in ("run_shell", "shell", "powershell"):
        cmd = str(obj.get("command") or obj.get("cmd") or "").strip()
        if not cmd:
            return None
        return ToolCall(
            call_id=f"free-{int(time.monotonic() * 1000)}",
            name="run_shell",
            args={"command": cmd, "label": str(obj.get("label", cmd[:40]))},
            received_ms=time.perf_counter() * 1000.0,
        )
    if tool == "drag_path":
        raw_pts = obj.get("points")
        if not isinstance(raw_pts, list) or not (2 <= len(raw_pts) <= 512):
            return None
        pts: list[list[float]] = []
        for p in raw_pts:
            if not isinstance(p, (list, tuple)) or len(p) != 2:
                return None
            try:
                pts.append([float(p[0]), float(p[1])])
            except (TypeError, ValueError):
                return None
        return ToolCall(
            call_id=f"free-{int(time.monotonic() * 1000)}",
            name="drag_path",
            args={
                "points": pts,
                "button": str(obj.get("button", "left")),
                "label": str(obj.get("label", "drag path")),
            },
            received_ms=time.perf_counter() * 1000.0,
        )
    if tool == "draw_paths":
        raw_paths = obj.get("paths")
        if not isinstance(raw_paths, list) or not (1 <= len(raw_paths) <= 64):
            return None
        paths: list[list[list[float]]] = []
        for raw_pts in raw_paths:
            if not isinstance(raw_pts, list) or not (2 <= len(raw_pts) <= 256):
                return None
            pts = []
            for p in raw_pts:
                if not isinstance(p, (list, tuple)) or len(p) != 2:
                    return None
                try:
                    pts.append([float(p[0]), float(p[1])])
                except (TypeError, ValueError):
                    return None
            paths.append(pts)
        delay_raw = obj.get("step_delay_ms", 4)
        try:
            step_delay_ms = max(0, min(20, int(delay_raw)))
        except (TypeError, ValueError):
            step_delay_ms = 4
        return ToolCall(
            call_id=f"free-{int(time.monotonic() * 1000)}",
            name="draw_paths",
            args={
                "paths": paths,
                "button": str(obj.get("button", "left")),
                "step_delay_ms": step_delay_ms,
                "label": str(obj.get("label", f"{len(paths)} strokes")),
            },
            received_ms=time.perf_counter() * 1000.0,
        )
    if tool == "look_at_screen":
        q = str(obj.get("question") or obj.get("prompt") or "What is currently on screen?").strip()
        return ToolCall(
            call_id=f"free-{int(time.monotonic() * 1000)}",
            name="look_at_screen",
            args={"question": q, "label": q[:40]},
            received_ms=time.perf_counter() * 1000.0,
        )
    if tool == "locate_and_click":
        target = str(obj.get("target") or obj.get("label") or "").strip()
        if not target:
            return None
        return ToolCall(
            call_id=f"free-{int(time.monotonic() * 1000)}",
            name="locate_and_click",
            args={
                "target": target,
                "label": str(obj.get("label", target)).strip()[:40],
                "button": str(obj.get("button", "left")),
                "double": bool(obj.get("double", False)),
            },
            received_ms=time.perf_counter() * 1000.0,
        )
    if tool == "draw_shape":
        shape = str(obj.get("shape", "")).strip().lower()
        if shape not in ("circle", "ellipse", "rectangle", "triangle", "line"):
            return None
        try:
            cx = max(0.05, min(0.95, float(obj.get("cx", 0.5))))
            cy = max(0.05, min(0.95, float(obj.get("cy", 0.55))))
            rx = max(0.01, min(0.45, float(obj.get("rx", obj.get("r", 0.12)))))
            ry = max(0.01, min(0.45, float(obj.get("ry", obj.get("r", rx)))))
        except (TypeError, ValueError):
            return None
        return ToolCall(
            call_id=f"free-{int(time.monotonic() * 1000)}",
            name="draw_shape",
            args={
                "shape": shape,
                "cx": cx,
                "cy": cy,
                "rx": rx,
                "ry": ry,
                "label": str(obj.get("label", f"draw {shape}")),
            },
            received_ms=time.perf_counter() * 1000.0,
        )
    if tool == "wait":
        try:
            ms = max(50, min(5000, int(obj.get("ms", 1000))))
        except (TypeError, ValueError):
            return None
        return ToolCall(
            call_id=f"free-{int(time.monotonic() * 1000)}",
            name="wait",
            args={"ms": ms, "label": f"wait {ms}ms"},
            received_ms=time.perf_counter() * 1000.0,
        )
    if tool == "sequence" and _depth == 0:
        raw_steps = obj.get("steps")
        if not isinstance(raw_steps, list) or not (1 <= len(raw_steps) <= 12):
            return None
        parsed_steps: list[dict[str, Any]] = []
        for step in raw_steps:
            if not isinstance(step, dict):
                return None
            sc = _validate_tool_obj(step, _depth=1)
            if sc is None:
                return None
            parsed_steps.append({"name": sc.name, "args": sc.args})
        return ToolCall(
            call_id=f"free-{int(time.monotonic() * 1000)}",
            name="sequence",
            args={"steps": parsed_steps, "label": str(obj.get("label", f"{len(parsed_steps)} steps"))},
            received_ms=time.perf_counter() * 1000.0,
        )
    if tool == "done" and _depth > 0:
        msg = str(obj.get("message") or obj.get("reply") or "done").strip()
        return ToolCall(
            call_id=f"free-{int(time.monotonic() * 1000)}",
            name="done",
            args={"message": msg, "label": msg[:40]},
            received_ms=time.perf_counter() * 1000.0,
        )
    if tool in ("stop_agent", "stop", "exit", "quit"):
        reason = str(obj.get("reason") or obj.get("message") or "user requested").strip()
        return ToolCall(
            call_id=f"free-{int(time.monotonic() * 1000)}",
            name="stop_agent",
            args={"reason": reason, "label": reason},
            received_ms=time.perf_counter() * 1000.0,
        )
    return None


def validate_tool_json(raw_text: str) -> ToolCall | None:
    """Parse and strictly validate JSON tool output from a vision/chat model."""
    obj = _extract_json_object(raw_text)
    if obj is None:
        return None
    return _validate_tool_obj(obj)


class FreeComboProvider(LiveProvider):
    """Turn-based free-tier provider pairing Groq Whisper STT with OpenRouter :free vision."""

    def __init__(
        self,
        models: ModelsConfig | None = None,
        *,
        groq_api_key: str | None = None,
        openrouter_api_key: str | None = None,
        stt_transport: SttTransportFn | None = None,
        vision_transport: VisionTransportFn | None = None,
        min_speech_bytes: int = 3200,  # ~100 ms at 16 kHz mono int16
        silence_flush_chunks: int = 20,  # ~400 ms trailing silence
    ) -> None:
        self.models = models if models is not None else ModelsConfig(provider="free_combo")
        self._groq_key = groq_api_key
        self._openrouter_key = openrouter_api_key
        if groq_api_key:
            register_secret_for_redaction(groq_api_key)
        if openrouter_api_key:
            register_secret_for_redaction(openrouter_api_key)
        self._stt_transport = stt_transport
        self._vision_transport = vision_transport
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
        self.estimated_cost_usd: float = 0.0
        self.frames_sent: int = 0
        self.audio_bytes_sent: int = 0
        self.last_transcript: str = ""
        self.last_message: str = ""
        self.last_error: str | None = None
        self._local_stt: Any = None

    def __repr__(self) -> str:
        return (
            f"FreeComboProvider(stt={self.models.fallback_stt_model!r}, "
            f"vision={self.models.fallback_vision_model!r}, connected={self._connected})"
        )

    def _resolve_groq_key(self) -> str | None:
        return self._groq_key or get_api_key("groq", allow_ci_env=False)

    def _resolve_openrouter_key(self) -> str | None:
        return self._openrouter_key or get_api_key("openrouter", allow_ci_env=False)

    def on_tool_call(self, handler: ToolCallHandler) -> None:
        self._tool_handler = handler

    async def connect(self) -> None:
        self._connected = True
        self.last_error = None

    async def send_frame(self, jpeg_bytes: bytes, frame_id: int) -> None:
        del frame_id
        self._latest_frame_jpeg = jpeg_bytes
        self.frames_sent += 1

    async def send_audio(self, pcm_chunk: bytes) -> None:
        if not self._connected:
            raise RuntimeError("FreeComboProvider is not connected")
        self.audio_bytes_sent += len(pcm_chunk)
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
                    await self.process_utterance(utterance)

    async def process_utterance(self, pcm_bytes: bytes) -> ToolCall | None:
        """Transcribe a buffered utterance with Groq Whisper and act on the latest frame."""
        t0 = time.perf_counter()
        wav_bytes = pcm16_to_wav_bytes(pcm_bytes)
        transcript = await self._transcribe(wav_bytes)
        self.last_transcript = transcript
        if not transcript.strip() or self._latest_frame_jpeg is None:
            return None

        raw_reply = await self._plan_vision(transcript, self._latest_frame_jpeg)
        self.last_ws_rtt_ms = (time.perf_counter() - t0) * 1000.0
        call = validate_tool_json(raw_reply)
        if call is None:
            if not self.last_error:
                msg = extract_assistant_message(raw_reply)
                if msg:
                    self.last_message = redact_text(msg)
                else:
                    self.last_error = f"No action parsed. Model said: {redact_text(raw_reply[:160]) or '(empty)'}"
            return None
        if self._tool_handler is not None:
            resp = await self._tool_handler(call)
            await self.send_tool_response(call.call_id, call.name, resp)
        return call

    async def submit_text_command(self, instruction: str) -> ToolCall | None:
        """Send a typed command + latest screenshot directly to OpenRouter."""
        if not instruction.strip():
            return None
        if self._latest_frame_jpeg is None:
            self.last_error = "No captured frame yet — wait for preview or click Snapshot."
            return None
        self.last_error = None
        self.last_message = ""
        t0 = time.perf_counter()
        raw_reply = await self._plan_vision(instruction.strip(), self._latest_frame_jpeg)
        self.last_ws_rtt_ms = (time.perf_counter() - t0) * 1000.0
        call = validate_tool_json(raw_reply)
        if call is None:
            if not self.last_error:
                msg = extract_assistant_message(raw_reply)
                if msg:
                    self.last_message = redact_text(msg)
                else:
                    self.last_error = f"No action parsed. Model said: {redact_text(raw_reply[:160]) or '(empty)'}"
            return None
        if self._tool_handler is not None:
            resp = await self._tool_handler(call)
            await self.send_tool_response(call.call_id, call.name, resp)
        return call

    async def send_recovery_crop(self, call_id: str, png_bytes: bytes, reason: str) -> None:
        if self._latest_frame_jpeg is None or self._tool_handler is None:
            return
        prompt = f"Previous snap missed ({call_id}: {reason}). Re-anchor on the red crosshair."
        raw = await self._plan_vision(prompt, png_bytes, mime_type="image/png")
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
        target_model = model or self.models.fallback_vision_model
        prompt = (
            f"Goal: {goal}\n"
            f"Context: {json.dumps(context or {}, separators=(',', ':'))}\n"
            "Return JSON with key 'steps'."
        )
        raw = await self._plan_vision(prompt, frame_jpeg, model_override=target_model)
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
        self._speech_buf.clear()

    async def _transcribe(self, wav_bytes: bytes) -> str:
        key = self._resolve_groq_key()
        if not key and self._stt_transport is None:
            # Fall back to offline in-process CPU Whisper when no Groq key is saved.
            try:
                if self._local_stt is None:
                    from open_skydive.local_stt import LocalWhisperStt

                    self._local_stt = LocalWhisperStt()
                # Skip the 44-byte WAV header to pass raw mono int16 PCM.
                pcm = wav_bytes[44:] if len(wav_bytes) > 44 else wav_bytes
                return await asyncio.to_thread(self._local_stt.transcribe_pcm16, pcm)
            except Exception as exc:
                self.last_error = (
                    "Missing Groq API key and local Whisper unavailable: "
                    f"{redact_text(str(exc))}"
                )
                logger.warning("%s", self.last_error)
                return ""
        if self._stt_transport is not None:
            return await self._stt_transport(wav_bytes, self.models.fallback_stt_model, key or "")
        assert key is not None
        return await asyncio.to_thread(self._http_groq_stt, wav_bytes, self.models.fallback_stt_model, key)

    async def _plan_vision(
        self,
        prompt: str,
        image_bytes: bytes,
        *,
        mime_type: str = "image/jpeg",
        model_override: str | None = None,
    ) -> str:
        key = self._resolve_openrouter_key()
        if not key and self._vision_transport is None:
            self.last_error = "Missing OpenRouter API key in Credential Manager (account='openrouter-api-key')."
            logger.warning("%s", self.last_error)
            return '{"tool":"none","message":"missing openrouter key"}'

        b64 = base64.b64encode(image_bytes).decode("ascii")
        primary = model_override or self.models.fallback_vision_model
        candidates = [primary]
        if self._vision_transport is None and model_override is None and primary == "openrouter/free":
            candidates.extend(
                m
                for m in (
                    "google/gemma-4-26b-a4b-it:free",
                    "google/gemma-4-31b-it:free",
                    "nvidia/nemotron-3.5-super-vl:free",
                    "particle-ai/particle-1:free",
                )
                if m != primary
            )

        last_err = ""
        for model_id in candidates:
            payload: dict[str, Any] = {
                "model": model_id,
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
            }
            try:
                if self._vision_transport is not None:
                    data = await self._vision_transport(payload, key or "")
                else:
                    assert key is not None
                    data = await asyncio.to_thread(self._http_openrouter_chat, payload, key)
                choices = data.get("choices") or []
                if not choices:
                    return ""
                content = (choices[0].get("message") or {}).get("content", "")
                return str(content)
            except Exception as exc:
                last_err = redact_text(str(exc))
                logger.warning("OpenRouter %s failed: %s", model_id, last_err)
                if "HTTP 429" not in last_err and "HTTP 503" not in last_err:
                    break

        self.last_error = f"OpenRouter unavailable: {last_err}"
        return ""

    @staticmethod
    def _http_groq_stt(wav_bytes: bytes, model: str, api_key: str) -> str:
        boundary = "----open-skydive-stt-boundary"
        body = (
            f"--{boundary}\r\n"
            'Content-Disposition: form-data; name="model"\r\n\r\n'
            f"{model}\r\n"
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
                "User-Agent": "open-skydive/0.1",
            },
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=20.0) as resp:
                data = json.loads(resp.read().decode("utf-8"))
                return str(data.get("text", ""))
        except urllib.error.HTTPError as exc:
            raise RuntimeError(f"Groq STT HTTP {exc.code}: {redact_text(str(exc.reason))}") from None
        except Exception as exc:
            raise RuntimeError(f"Groq STT failed: {redact_text(str(exc))}") from None

    @staticmethod
    def _http_openrouter_chat(payload: dict[str, Any], api_key: str) -> dict[str, Any]:
        req = urllib.request.Request(
            OPENROUTER_CHAT_URL,
            data=json.dumps(payload).encode("utf-8"),
            headers={
                "Authorization": f"Bearer {api_key}",
                "Content-Type": "application/json",
            },
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=30.0) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            raise RuntimeError(f"OpenRouter HTTP {exc.code}: {redact_text(str(exc.reason))}") from None
        except Exception as exc:
            raise RuntimeError(f"OpenRouter request failed: {redact_text(str(exc))}") from None
