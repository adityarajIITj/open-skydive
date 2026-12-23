"""Unit tests for GeminiLiveProvider wire formatting, tool dispatch, escalation & secret redaction."""

from __future__ import annotations

import asyncio
import base64
import json
from typing import Any

import pytest

from open_skydive.config import ModelsConfig
from open_skydive.keys import REDACTED, clear_redaction_registry
from open_skydive.providers.base import ToolCall
from open_skydive.providers.gemini_live import GeminiLiveProvider


class FakeWebSocket:
    def __init__(self, incoming: list[str] | None = None) -> None:
        self.sent: list[dict[str, Any]] = []
        self._queue: asyncio.Queue[str | None] = asyncio.Queue()
        for msg in incoming or []:
            self._queue.put_nowait(msg)
        self.closed = False

    async def send(self, data: str) -> None:
        self.sent.append(json.loads(data))

    async def close(self) -> None:
        self.closed = True
        self._queue.put_nowait(None)

    def __aiter__(self):
        return self

    async def __anext__(self) -> str:
        item = await self._queue.get()
        if item is None:
            raise StopAsyncIteration
        return item


@pytest.fixture(autouse=True)
def _clean_secrets():
    clear_redaction_registry()
    yield
    clear_redaction_registry()


async def test_gemini_live_wire_protocol_and_tool_dispatch() -> None:
    audio_out: list[bytes] = []
    seen_calls: list[ToolCall] = []
    fake_key = "AIza" + "SyFAKE_GEMINI_LIVE_TEST_KEY_000111222"

    server_msgs = [
        json.dumps(
            {
                "serverContent": {
                    "modelTurn": {
                        "parts": [
                            {
                                "inlineData": {
                                    "mimeType": "audio/pcm;rate=24000",
                                    "data": base64.b64encode(b"\x01\x02\x03\x04").decode("ascii"),
                                }
                            }
                        ]
                    }
                }
            }
        ),
        json.dumps(
            {
                "toolCall": {
                    "functionCalls": [
                        {
                            "id": "call-42",
                            "name": "click_anchor",
                            "args": {"x": 500, "y": 300, "label": "Save button"},
                        }
                    ]
                }
            }
        ),
    ]
    ws = FakeWebSocket(server_msgs)
    connected_urls: list[str] = []

    async def fake_connect(url: str):
        connected_urls.append(url)
        return ws

    provider = GeminiLiveProvider(
        ModelsConfig(live_model="gemini-live-1", escalation_model="gemini-4-neon"),
        api_key=fake_key,
        ws_connect=fake_connect,
        on_audio_out=audio_out.append,
    )

    async def handler(call: ToolCall) -> dict[str, Any]:
        seen_calls.append(call)
        return {"status": "dry_run_click", "x": 505, "y": 302}

    provider.on_tool_call(handler)
    await provider.connect()
    await provider.send_audio(b"\x00" * 640)
    await provider.send_frame(b"\xff\xd8JPEG", frame_id=1)
    await provider.send_recovery_crop("call-42", b"\x89PNG", "low conf")
    await asyncio.sleep(0.05)
    await provider.close()

    assert fake_key not in repr(provider)
    assert connected_urls[0].endswith(f"?key={fake_key}")
    assert ws.sent[0]["setup"]["model"] == "models/gemini-live-1"
    assert ws.sent[1]["realtimeInput"]["mediaChunks"][0]["mimeType"] == "audio/pcm;rate=16000"
    assert ws.sent[2]["realtimeInput"]["mediaChunks"][0]["mimeType"] == "image/jpeg"
    assert ws.sent[3]["clientContent"]["turns"][0]["parts"][1]["inlineData"]["mimeType"] == "image/png"
    assert any("toolResponse" in m for m in ws.sent)
    assert audio_out == [b"\x01\x02\x03\x04"]
    assert len(seen_calls) == 1 and seen_calls[0].call_id == "call-42"
    assert provider.frames_sent == 1
    assert provider.audio_bytes_sent == 640
    assert provider.estimated_cost_usd > 0


async def test_gemini_live_redacts_key_in_connect_error() -> None:
    fake_key = "AIza" + "SySUPER_SECRET_ERROR_TEST_KEY_999888"

    async def failing_connect(url: str):
        raise ConnectionError(f"Handshake rejected for {url}")

    provider = GeminiLiveProvider(api_key=fake_key, ws_connect=failing_connect)
    with pytest.raises(RuntimeError) as exc_info:
        await provider.connect()
    assert fake_key not in str(exc_info.value)
    assert REDACTED in str(exc_info.value)


async def test_gemini_live_escalation_to_neon() -> None:
    seen_models: list[str] = []

    async def fake_escalation(model: str, payload: dict[str, Any], key: str) -> dict[str, Any]:
        del key
        seen_models.append(model)
        assert payload["generationConfig"]["responseMimeType"] == "application/json"
        return {
            "candidates": [
                {
                    "content": {
                        "parts": [{"text": json.dumps({"steps": [{"action": "click", "label": "Retry"}]})}]
                    }
                }
            ]
        }

    provider = GeminiLiveProvider(
        ModelsConfig(escalation_model="gemini-4-neon"),
        api_key="AIza" + "SyESCALATION_TEST_KEY_111222333444",
        escalation_transport=fake_escalation,
    )
    plan = await provider.escalate(frame_jpeg=b"\xff\xd8JPEG", goal="Finish wizard")
    assert seen_models == ["gemini-4-neon"]
    assert plan.model == "gemini-4-neon"
    assert plan.steps == [{"action": "click", "label": "Retry"}]
