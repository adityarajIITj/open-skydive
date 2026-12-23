"""Gemini Live WebSocket provider with escalation calls to gemini-4-neon / gemini-4-carbon.

Security:
- BYOK key is fetched from Windows Credential Manager via open_skydive.keys.require_api_key().
- Keys are never logged or leaked into exception messages (redacted via redact_text).
- Supports dependency-injected WebSocket & escalation transports for deterministic testing.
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

from open_skydive.config import ModelsConfig
from open_skydive.keys import redact_text, register_secret_for_redaction, require_api_key
from open_skydive.providers.base import EscalationPlan, LiveProvider, ToolCall, ToolCallHandler

logger = logging.getLogger(__name__)

GEMINI_LIVE_WS_BASE = (
    "wss://generativelanguage.googleapis.com/ws/"
    "google.ai.generativelanguage.v1alpha.GenerativeService.BidiGenerateContent"
)
GEMINI_GENERATE_BASE = "https://generativelanguage.googleapis.com/v1beta/models"

WsConnectFn = Callable[[str], Awaitable[Any]]
EscalationTransportFn = Callable[[str, dict[str, Any], str], Awaitable[dict[str, Any]]]

# Rough conservative per-event cost estimates for session budget guardrails.
EST_COST_PER_FRAME_USD = 0.0002
EST_COST_PER_AUDIO_SEC_USD = 0.0001
EST_COST_PER_ESCALATION_USD = 0.005

DESKTOP_TOOL_DECLARATIONS: list[dict[str, Any]] = [
    {
        "name": "click_anchor",
        "description": (
            "Click near a rough (x, y) anchor in the 1280x720 desktop frame. "
            "Provide a concise 2-4 word target label for deterministic local snapping."
        ),
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "x": {"type": "INTEGER"},
                "y": {"type": "INTEGER"},
                "label": {"type": "STRING"},
                "button": {"type": "STRING", "enum": ["left", "right", "middle"]},
                "double": {"type": "BOOLEAN"},
                "window": {"type": "STRING"},
            },
            "required": ["x", "y", "label"],
        },
    },
    {
        "name": "type_text",
        "description": "Type text into the focused control.",
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "text": {"type": "STRING"},
                "label": {"type": "STRING"},
            },
            "required": ["text"],
        },
    },
]


def format_quota_diagnostic(status_code: int | str, detail: str = "", model: str = "") -> str:
    """Turn 429 / RESOURCE_EXHAUSTED / limit: 0 errors into clear, redacted billing guidance."""
    safe_detail = redact_text(detail)
    code_str = str(status_code)
    is_quota = (
        code_str == "429"
        or "RESOURCE_EXHAUSTED" in safe_detail.upper()
        or "LIMIT: 0" in safe_detail.upper()
        or "QUOTA" in safe_detail.upper()
    )
    target = f" for model {model!r}" if model else ""
    if is_quota:
        return (
            f"Gemini quota/rate-limit hit ({code_str}){target}. "
            "Check Google AI Studio / Cloud project billing, Prepay credits, or spend-cap settings "
            "(free-tier projects may have limit: 0 on paid Live/escalation models). "
            f"Detail: {safe_detail or 'Too Many Requests'}. "
            "Tip: set provider='mock' or provider='free_combo' in config.toml for zero-billing runs."
        )
    return f"Gemini API error ({code_str}){target}: {safe_detail}"


class GeminiLiveProvider(LiveProvider):
    """Direct-stream Gemini Live WebSocket client + REST escalation caller."""

    def __init__(
        self,
        models: ModelsConfig | None = None,
        *,
        api_key: str | None = None,
        ws_url: str | None = None,
        ws_connect: WsConnectFn | None = None,
        escalation_transport: EscalationTransportFn | None = None,
        on_audio_out: Callable[[bytes], None] | None = None,
        system_instruction: str | None = None,
    ) -> None:
        self.models = models if models is not None else ModelsConfig(provider="gemini")
        self._explicit_api_key = api_key
        self._ws_url = ws_url
        if api_key:
            register_secret_for_redaction(api_key)
        self._ws_connect = ws_connect
        self._escalation_transport = escalation_transport
        self._on_audio_out = on_audio_out
        self._system_instruction = system_instruction or (
            "You are open-skydive, a low-latency Windows desktop assistant. "
            "Emit rough (x, y) anchor tool calls with concise 2-4 word labels."
        )
        self._ws: Any = None
        self._send_lock = asyncio.Lock()
        self._recv_task: asyncio.Task[None] | None = None
        self._tool_handler: ToolCallHandler | None = None
        self._connected = False
        self._last_send_ts: float | None = None
        self.last_ws_rtt_ms: float | None = None
        self.last_error: str | None = None
        self.estimated_cost_usd: float = 0.0
        self.frames_sent: int = 0
        self.audio_bytes_sent: int = 0

    def __repr__(self) -> str:
        return (
            f"GeminiLiveProvider(live_model={self.models.active_live_model!r}, "
            f"escalation_model={self.models.escalation_model!r}, connected={self._connected})"
        )

    def _get_key(self) -> str:
        if self._explicit_api_key:
            register_secret_for_redaction(self._explicit_api_key)
            return self._explicit_api_key
        return require_api_key(self.models.provider)

    def on_tool_call(self, handler: ToolCallHandler) -> None:
        self._tool_handler = handler

    async def connect(self) -> None:
        if self._connected:
            return
        key = self._get_key()
        base_url = self._ws_url or GEMINI_LIVE_WS_BASE
        sep = "&" if "?" in base_url else "?"
        url = f"{base_url}{sep}key={key}"
        try:
            if self._ws_connect is not None:
                self._ws = await self._ws_connect(url)
            else:
                import websockets

                self._ws = await websockets.connect(url, max_size=4 * 1024 * 1024)
        except Exception as exc:
            raise RuntimeError(f"Failed to connect to Gemini Live: {redact_text(str(exc))}") from None

        setup_msg = {
            "setup": {
                "model": f"models/{self.models.active_live_model}",
                "generationConfig": {
                    "responseModalities": ["AUDIO"],
                },
                "systemInstruction": {
                    "parts": [{"text": self._system_instruction}],
                },
                "tools": [{"functionDeclarations": DESKTOP_TOOL_DECLARATIONS}],
            }
        }
        await self._send_json(setup_msg)
        self._connected = True
        self._recv_task = asyncio.create_task(self._recv_loop(), name="gemini-live-recv")

    async def send_audio(self, pcm_chunk: bytes) -> None:
        if not self._connected or self._ws is None:
            raise RuntimeError("GeminiLiveProvider is not connected")
        msg = {
            "realtimeInput": {
                "mediaChunks": [
                    {
                        "mimeType": "audio/pcm;rate=16000",
                        "data": base64.b64encode(pcm_chunk).decode("ascii"),
                    }
                ]
            }
        }
        self._last_send_ts = time.perf_counter()
        await self._send_json(msg)
        self.audio_bytes_sent += len(pcm_chunk)
        # 16 kHz * 2 bytes/sample = 32,000 bytes/sec
        self.estimated_cost_usd += (len(pcm_chunk) / 32000.0) * EST_COST_PER_AUDIO_SEC_USD

    async def send_frame(self, jpeg_bytes: bytes, frame_id: int) -> None:
        if not self._connected or self._ws is None:
            raise RuntimeError("GeminiLiveProvider is not connected")
        msg = {
            "realtimeInput": {
                "mediaChunks": [
                    {
                        "mimeType": "image/jpeg",
                        "data": base64.b64encode(jpeg_bytes).decode("ascii"),
                    }
                ]
            }
        }
        self._last_send_ts = time.perf_counter()
        await self._send_json(msg)
        self.frames_sent += 1
        self.estimated_cost_usd += EST_COST_PER_FRAME_USD
        logger.debug("Sent frame_id=%d (%d bytes)", frame_id, len(jpeg_bytes))

    async def send_tool_response(self, call_id: str, name: str, response: dict[str, Any]) -> None:
        if not self._connected or self._ws is None:
            return
        msg = {
            "toolResponse": {
                "functionResponses": [
                    {
                        "id": call_id,
                        "name": name,
                        "response": response,
                    }
                ]
            }
        }
        await self._send_json(msg)

    async def send_recovery_crop(self, call_id: str, png_bytes: bytes, reason: str) -> None:
        """Send a 256x256 crosshair recovery crop back to the active Live session."""
        if not self._connected or self._ws is None:
            return
        msg = {
            "clientContent": {
                "turns": [
                    {
                        "role": "user",
                        "parts": [
                            {"text": f"Snap miss for call {call_id}: {reason}. Re-anchor using the red crosshair."},
                            {
                                "inlineData": {
                                    "mimeType": "image/png",
                                    "data": base64.b64encode(png_bytes).decode("ascii"),
                                }
                            },
                        ],
                    }
                ],
                "turnComplete": True,
            }
        }
        await self._send_json(msg)

    async def escalate(
        self,
        *,
        frame_jpeg: bytes,
        goal: str,
        model: str | None = None,
        context: dict[str, Any] | None = None,
    ) -> EscalationPlan:
        t0 = time.perf_counter()
        target_model = model or self.models.escalation_model
        key = self._get_key()
        prompt = (
            f"Goal: {goal}\n"
            f"Context: {json.dumps(context or {}, separators=(',', ':'))}\n"
            "Return ONLY a JSON object with key 'steps' containing an ordered list of UI actions."
        )
        payload: dict[str, Any] = {
            "contents": [
                {
                    "role": "user",
                    "parts": [
                        {"text": prompt},
                        {
                            "inlineData": {
                                "mimeType": "image/jpeg",
                                "data": base64.b64encode(frame_jpeg).decode("ascii"),
                            }
                        },
                    ],
                }
            ],
            "generationConfig": {"responseMimeType": "application/json"},
        }

        if self._escalation_transport is not None:
            data = await self._escalation_transport(target_model, payload, key)
        else:
            url = f"{GEMINI_GENERATE_BASE}/{target_model}:generateContent?key={key}"
            data = await asyncio.to_thread(self._http_post_json, url, payload)

        raw_text = self._extract_text(data)
        steps = self._parse_steps(raw_text)
        self.estimated_cost_usd += EST_COST_PER_ESCALATION_USD
        return EscalationPlan(
            model=target_model,
            steps=steps,
            raw_text=raw_text,
            estimated_cost_usd=EST_COST_PER_ESCALATION_USD,
            latency_ms=(time.perf_counter() - t0) * 1000.0,
        )

    async def close(self) -> None:
        self._connected = False
        if self._recv_task is not None:
            self._recv_task.cancel()
            try:
                await self._recv_task
            except (asyncio.CancelledError, Exception):
                pass
            self._recv_task = None
        if self._ws is not None:
            try:
                await self._ws.close()
            except Exception:
                pass
            self._ws = None

    async def _send_json(self, obj: dict[str, Any]) -> None:
        async with self._send_lock:
            ws = self._ws
            if ws is None:
                return
            try:
                await ws.send(json.dumps(obj, separators=(",", ":")))
            except Exception as exc:
                self.last_error = format_quota_diagnostic("ws_send", str(exc), model=self.models.active_live_model)
                self._connected = False
                raise RuntimeError(self.last_error) from None

    async def _recv_loop(self) -> None:
        assert self._ws is not None
        try:
            async for raw in self._ws:
                now = time.perf_counter()
                if self._last_send_ts is not None:
                    self.last_ws_rtt_ms = (now - self._last_send_ts) * 1000.0
                await self._handle_server_message(raw, now)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.warning("Gemini Live recv loop ended: %s", redact_text(str(exc)))
            self._connected = False

    async def _handle_server_message(self, raw: str | bytes, now_perf: float) -> None:
        try:
            msg = json.loads(raw)
        except Exception:
            return

        # 0. Server error / quota exhaustion frame (429 / RESOURCE_EXHAUSTED / limit: 0)
        err_obj = msg.get("error")
        if isinstance(err_obj, dict):
            code = err_obj.get("code", err_obj.get("status", "error"))
            detail = str(err_obj.get("message", err_obj))
            diag = format_quota_diagnostic(code, detail, model=self.models.active_live_model)
            self.last_error = diag
            logger.warning("%s", diag)
            self._connected = False
            return

        # 1. Server audio output chunks
        server_content = msg.get("serverContent") or {}
        model_turn = server_content.get("modelTurn") or {}
        for part in model_turn.get("parts") or []:
            inline = part.get("inlineData") or {}
            mime = inline.get("mimeType", "")
            data_b64 = inline.get("data")
            if data_b64 and mime.startswith("audio/") and self._on_audio_out is not None:
                self._on_audio_out(base64.b64decode(data_b64))

        # 2. Tool calls (rough (x, y) anchors)
        tool_call_msg = msg.get("toolCall") or {}
        for fc in tool_call_msg.get("functionCalls") or []:
            call = ToolCall(
                call_id=str(fc.get("id", "")),
                name=str(fc.get("name", "")),
                args=dict(fc.get("args") or {}),
                received_ms=now_perf * 1000.0,
            )
            if self._tool_handler is not None:
                result = await self._tool_handler(call)
                await self.send_tool_response(call.call_id, call.name, result)

    @staticmethod
    def _http_post_json(url: str, payload: dict[str, Any]) -> dict[str, Any]:
        body = json.dumps(payload).encode("utf-8")
        req = urllib.request.Request(
            url,
            data=body,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=20.0) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            body = ""
            try:
                body = exc.read().decode("utf-8", errors="ignore")
            except Exception:
                pass
            raise RuntimeError(format_quota_diagnostic(exc.code, body or str(exc.reason))) from None
        except Exception as exc:
            raise RuntimeError(f"Escalation request failed: {redact_text(str(exc))}") from None

    @staticmethod
    def _extract_text(data: dict[str, Any]) -> str:
        candidates = data.get("candidates") or []
        if not candidates:
            return ""
        parts = (candidates[0].get("content") or {}).get("parts") or []
        return "".join(str(p.get("text", "")) for p in parts)

    @staticmethod
    def _parse_steps(raw_text: str) -> list[dict[str, Any]]:
        if not raw_text.strip():
            return []
        try:
            parsed = json.loads(raw_text)
        except json.JSONDecodeError:
            return [{"raw": raw_text.strip()}]
        if isinstance(parsed, dict) and isinstance(parsed.get("steps"), list):
            return [s if isinstance(s, dict) else {"action": str(s)} for s in parsed["steps"]]
        if isinstance(parsed, list):
            return [s if isinstance(s, dict) else {"action": str(s)} for s in parsed]
        return [parsed] if isinstance(parsed, dict) else [{"action": str(parsed)}]
