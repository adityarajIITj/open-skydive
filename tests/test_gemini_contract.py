"""Tier-2 loopback WebSocket contract tests for unfunded Gemini Live & escalation endpoints.

Covers all 4 contract cases specified in FURTHER_PLAN.md:
1. Valid rough (x, y) anchor tool calls + partial audio playback chunks.
2. Mid-sentence user barge-in verifying speaker ring buffer flushes in < 20 ms.
3. Simulated 429 RESOURCE_EXHAUSTED / limit: 0 responses with redacted billing diagnostics.
4. Repeated failed clicks verifying escalation payload formatting for gemini-4-neon / gemini-4-carbon.
"""

from __future__ import annotations

import asyncio
import base64
import json
import struct
from typing import Any

import pytest
import websockets

from open_skydive.anchor_snap import AnchorSnapResolver, LocalSnapPrediction, UiaHit
from open_skydive.audio import CHUNK_SAMPLES
from open_skydive.config import AppConfig, ModelsConfig
from open_skydive.keys import REDACTED, clear_redaction_registry
from open_skydive.loop import AgentLoop, CapturedFrame
from open_skydive.providers.base import ToolCall
from open_skydive.providers.gemini_live import GeminiLiveProvider, format_quota_diagnostic


class _FakeUia:
    def __init__(self, hit: UiaHit | None) -> None:
        self.hit = hit

    def hit_test(self, x: int, y: int) -> UiaHit | None:
        return self.hit


class _LowConfGrounder:
    def predict(self, crop_rgba: bytes, width: int, height: int, label: str) -> LocalSnapPrediction:
        return LocalSnapPrediction(dx=0.0, dy=0.0, confidence=0.1)


class _StaticFrames:
    def __init__(self) -> None:
        self._crop = bytes([25, 25, 30, 255]) * (256 * 256)
        self._patch = bytes([25, 25, 30, 255]) * (64 * 64)

    def grab_if_changed(self, diff_threshold: float) -> CapturedFrame | None:
        return CapturedFrame(frame_id=1, jpeg_bytes=b"\xff\xd8\xff\xe0MOCK", diff=0.25, capture_ms=1.5, encode_ms=2.2)

    def grab_crop_256(self, x: int, y: int) -> bytes | None:
        return self._crop

    def grab_patch_64(self, x: int, y: int) -> bytes | None:
        return self._patch


class _DryRunExec:
    def __init__(self) -> None:
        self.clicks: list[tuple[int, int, bool, str]] = []

    def click(self, x: int, y: int, *, button: str = "left", double: bool = False, dry_run: bool = True, label: str = "") -> float:
        self.clicks.append((x, y, dry_run, label))
        return 0.3


@pytest.fixture(autouse=True)
def _clear_keys():
    clear_redaction_registry()
    yield
    clear_redaction_registry()


async def _start_loopback(handler):
    server = await websockets.serve(handler, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    return server, f"ws://127.0.0.1:{port}"


async def test_contract_tool_call_and_audio_playback_over_loopback() -> None:
    received_setup: list[dict[str, Any]] = []
    received_tool_responses: list[dict[str, Any]] = []
    audio_chunk = b"\x10\x00" * 240  # 24 kHz partial playback chunk

    async def server_handler(ws):
        setup = json.loads(await ws.recv())
        received_setup.append(setup)
        await ws.send(json.dumps({"setupComplete": {}}))
        # Stream partial audio + rough anchor tool call
        await ws.send(
            json.dumps(
                {
                    "serverContent": {
                        "modelTurn": {
                            "parts": [
                                {
                                    "inlineData": {
                                        "mimeType": "audio/pcm;rate=24000",
                                        "data": base64.b64encode(audio_chunk).decode("ascii"),
                                    }
                                }
                            ]
                        }
                    }
                }
            )
        )
        await ws.send(
            json.dumps(
                {
                    "toolCall": {
                        "functionCalls": [
                            {
                                "id": "loopback-1",
                                "name": "click_anchor",
                                "args": {"x": 502, "y": 298, "label": "Save", "window": "Notepad"},
                            }
                        ]
                    }
                }
            )
        )
        async for msg in ws:
            parsed = json.loads(msg)
            if "toolResponse" in parsed:
                received_tool_responses.append(parsed)
                break

    server, ws_url = await _start_loopback(server_handler)
    try:
        cfg = AppConfig()
        cfg.models.provider = "gemini"
        hit = UiaHit(center_x=500, center_y=300, left=480, top=280, right=520, bottom=320, name="Save")
        exec_ = _DryRunExec()
        loop_ref: dict[str, AgentLoop] = {}
        provider = GeminiLiveProvider(
            cfg.models,
            api_key="AQ." + "LOOPBACK_TEST_KEY_000111222333444",
            ws_url=ws_url,
            on_audio_out=lambda pcm: loop_ref["loop"].audio.speaker.enqueue(pcm),
        )
        loop = AgentLoop(
            cfg,
            provider=provider,
            resolver=AnchorSnapResolver(cfg.grounding, uia_resolver=_FakeUia(hit)),
            frame_source=_StaticFrames(),
            input_executor=exec_,
        )
        loop_ref["loop"] = loop
        await loop.start()
        await asyncio.sleep(0.15)
        await loop.stop("done")

        assert received_setup[0]["setup"]["model"] == "models/gemini-live-1"
        assert exec_.clicks == [(500, 300, True, "Save")]
        assert len(received_tool_responses) == 1
        assert received_tool_responses[0]["toolResponse"]["functionResponses"][0]["response"]["status"] == "dry_run_click"
    finally:
        server.close()
        await server.wait_closed()


async def test_contract_mid_sentence_barge_in_flushes_under_20ms() -> None:
    async def server_handler(ws):
        await ws.recv()  # setup
        await ws.send(json.dumps({"setupComplete": {}}))
        for _ in range(4):
            await ws.send(
                json.dumps(
                    {
                        "serverContent": {
                            "modelTurn": {
                                "parts": [
                                    {
                                        "inlineData": {
                                            "mimeType": "audio/pcm;rate=24000",
                                            "data": base64.b64encode(b"\x20\x00" * 480).decode("ascii"),
                                        }
                                    }
                                ]
                            }
                        }
                    }
                )
            )
        async for _ in ws:
            pass

    server, ws_url = await _start_loopback(server_handler)
    try:
        cfg = AppConfig()
        cfg.models.provider = "gemini"
        cfg.models.full_duplex = True  # gemini-live-duplex-1
        loop_ref: dict[str, AgentLoop] = {}
        provider = GeminiLiveProvider(
            cfg.models,
            api_key="AQ." + "BARGE_IN_TEST_KEY_000111222333444",
            ws_url=ws_url,
            on_audio_out=lambda pcm: loop_ref["loop"].audio.speaker.enqueue(pcm),
        )
        loop = AgentLoop(cfg, provider=provider, resolver=AnchorSnapResolver(cfg.grounding))
        loop_ref["loop"] = loop
        await loop.start()
        await asyncio.sleep(0.1)
        assert loop.audio.speaker.pending_chunks >= 1

        loud = struct.pack(f"<{CHUNK_SAMPLES}h", *([9000] * CHUNK_SAMPLES))
        await loop.ingest_audio_chunk(loud)
        did_barge = await loop.ingest_audio_chunk(loud)
        assert did_barge is True
        assert loop.audio.last_flush_ms is not None and loop.audio.last_flush_ms < 20.0
        assert loop.audio.speaker.pending_chunks == 0
        await loop.stop("done")
    finally:
        server.close()
        await server.wait_closed()


async def test_contract_429_resource_exhausted_redacted_diagnostic() -> None:
    secret = "AQ." + "QUOTA_429_SECRET_KEY_999888777666"

    async def server_handler(ws):
        await ws.recv()
        await ws.send(
            json.dumps(
                {
                    "error": {
                        "code": 429,
                        "status": "RESOURCE_EXHAUSTED",
                        "message": f"Quota exceeded limit: 0 for key={secret}",
                    }
                }
            )
        )
        await ws.close()

    server, ws_url = await _start_loopback(server_handler)
    try:
        provider = GeminiLiveProvider(
            ModelsConfig(provider="gemini", live_model="gemini-live-1"),
            api_key=secret,
            ws_url=ws_url,
        )
        await provider.connect()
        await asyncio.sleep(0.1)
        await provider.close()

        assert provider.last_error is not None
        assert "billing" in provider.last_error.lower()
        assert "prepay" in provider.last_error.lower()
        assert "spend-cap" in provider.last_error.lower()
        assert secret not in provider.last_error
        assert REDACTED in provider.last_error
        assert "billing" in format_quota_diagnostic(429, f"limit: 0 {secret}", model="gemini-4-neon").lower()
    finally:
        server.close()
        await server.wait_closed()


@pytest.mark.parametrize("esc_model", ["gemini-4-neon", "gemini-4-carbon"])
async def test_contract_escalation_payload_for_neon_and_carbon(esc_model: str) -> None:
    captured: list[tuple[str, dict[str, Any]]] = []

    async def fake_escalation(model: str, payload: dict[str, Any], _key: str) -> dict[str, Any]:
        captured.append((model, payload))
        return {
            "candidates": [
                {
                    "content": {
                        "parts": [{"text": json.dumps({"steps": [{"action": "reanchor", "label": "Tab"}]})}]
                    }
                }
            ]
        }

    cfg = AppConfig()
    cfg.models.provider = "gemini"
    cfg.models.escalation_model = esc_model
    provider = GeminiLiveProvider(
        cfg.models,
        api_key="AQ." + "ESCALATION_CONTRACT_KEY_555666777",
        escalation_transport=fake_escalation,
    )
    loop = AgentLoop(
        cfg,
        provider=provider,
        resolver=AnchorSnapResolver(cfg.grounding, uia_resolver=_FakeUia(None), local_grounder=_LowConfGrounder()),
        frame_source=_StaticFrames(),
    )
    await loop.poll_capture_once()
    call = ToolCall(call_id="esc-1", name="click_anchor", args={"x": 300, "y": 200, "label": "Hidden tab", "window": "App"})
    r1 = await loop.handle_tool_call(call)
    r2 = await loop.handle_tool_call(call)

    assert r1["status"] == "miss_recovery"
    assert r2["escalated_to"] == esc_model
    assert len(captured) == 1
    assert captured[0][0] == esc_model
    parts = captured[0][1]["contents"][0]["parts"]
    assert parts[1]["inlineData"]["mimeType"] == "image/jpeg"
    assert captured[0][1]["generationConfig"]["responseMimeType"] == "application/json"
