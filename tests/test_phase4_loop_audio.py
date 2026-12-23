"""Phase 4 acceptance tests: fixed audio ring buffer, <20ms barge-in, loop overhead & escalation."""

from __future__ import annotations

import json
import struct
from typing import Any

from open_skydive.anchor_snap import AnchorSnapResolver, LocalSnapPrediction, UiaHit
from open_skydive.audio import CHUNK_BYTES, CHUNK_SAMPLES, RING_CAPACITY_BYTES, AudioPipeline, PcmRingBuffer
from open_skydive.config import AppConfig
from open_skydive.loop import AgentLoop, CapturedFrame, LatestFrameSlot
from open_skydive.providers.base import EscalationPlan, LiveProvider, ToolCall, ToolCallHandler


def _pcm_chunk(amplitude: int) -> bytes:
    return struct.pack(f"<{CHUNK_SAMPLES}h", *([amplitude] * CHUNK_SAMPLES))


class MockProvider(LiveProvider):
    def __init__(self) -> None:
        self.connected = False
        self.audio_chunks = 0
        self.frames: list[tuple[int, int]] = []
        self.recoveries: list[tuple[str, int]] = []
        self.escalations: list[str] = []
        self.last_ws_rtt_ms = 12.5
        self.estimated_cost_usd = 0.0
        self._handler: ToolCallHandler | None = None

    async def connect(self) -> None:
        self.connected = True

    async def send_audio(self, pcm_chunk: bytes) -> None:
        self.audio_chunks += 1

    async def send_frame(self, jpeg_bytes: bytes, frame_id: int) -> None:
        self.frames.append((frame_id, len(jpeg_bytes)))

    async def send_recovery_crop(self, call_id: str, png_bytes: bytes, reason: str) -> None:
        self.recoveries.append((call_id, len(png_bytes)))

    def on_tool_call(self, handler: ToolCallHandler) -> None:
        self._handler = handler

    async def escalate(
        self,
        *,
        frame_jpeg: bytes,
        goal: str,
        model: str | None = None,
        context: dict[str, Any] | None = None,
    ) -> EscalationPlan:
        chosen = model or "gemini-4-neon"
        self.escalations.append(chosen)
        return EscalationPlan(model=chosen, steps=[{"action": "wait_and_retry"}])

    async def close(self) -> None:
        self.connected = False


class MockUia:
    def __init__(self, hit: UiaHit | None) -> None:
        self.hit = hit

    def hit_test(self, x: int, y: int) -> UiaHit | None:
        return self.hit


class MockGrounder:
    def __init__(self, pred: LocalSnapPrediction) -> None:
        self.pred = pred

    def predict(self, crop_rgba: bytes, width: int, height: int, label: str) -> LocalSnapPrediction:
        return self.pred


class MockFrameSource:
    def __init__(self) -> None:
        self.seq = 0
        self._crop = bytes([30, 30, 30, 255]) * (256 * 256)
        self._patch = bytes([30, 30, 30, 255]) * (64 * 64)

    def grab_if_changed(self, diff_threshold: float) -> CapturedFrame | None:
        self.seq += 1
        return CapturedFrame(frame_id=self.seq, jpeg_bytes=b"\xff\xd8FAKEJPEG", diff=0.2, capture_ms=2.1, encode_ms=3.4)

    def grab_crop_256(self, x: int, y: int) -> bytes | None:
        return self._crop

    def grab_patch_64(self, x: int, y: int) -> bytes | None:
        return self._patch


class MockInputExecutor:
    def __init__(self) -> None:
        self.calls: list[tuple[int, int, bool, str]] = []

    def click(self, x: int, y: int, *, button: str = "left", double: bool = False, dry_run: bool = True, label: str = "") -> float:
        self.calls.append((x, y, dry_run, label))
        return 0.4


class MockKillSwitch:
    def __init__(self) -> None:
        self.aborted = False

    def is_aborted(self) -> bool:
        return self.aborted

    def reset(self) -> None:
        self.aborted = False


def test_ring_buffer_fixed_62_5kb_capacity() -> None:
    ring = PcmRingBuffer()
    assert ring.capacity_bytes == 64_000 == RING_CAPACITY_BYTES
    assert CHUNK_BYTES == 640

    # Write 10 seconds of 20 ms chunks (500 chunks)
    for i in range(500):
        ring.write(_pcm_chunk(i % 1000))
    assert ring.capacity_bytes == 64_000
    assert ring.size_bytes == 64_000
    assert ring.total_written_bytes == 500 * CHUNK_BYTES
    latest = ring.read_latest(CHUNK_BYTES)
    assert len(latest) == CHUNK_BYTES


def test_vad_barge_in_flushes_speaker_under_20ms() -> None:
    flushed = []
    pipe = AudioPipeline(vad_barge_in=True, on_flush=lambda: flushed.append(True))
    gen_before = pipe.speaker.generation
    pipe.speaker.enqueue(b"\x00" * 1024, expected_generation=gen_before)
    assert pipe.speaker.is_playing is True

    # Two loud chunks trigger speech onset and flush playback
    pipe.ingest_mic_chunk(_pcm_chunk(6000))
    vad, barge_in = pipe.ingest_mic_chunk(_pcm_chunk(6000))
    assert vad.is_speech is True
    assert barge_in is True
    assert pipe.last_flush_ms is not None and pipe.last_flush_ms < 20.0
    assert pipe.speaker.pending_chunks == 0
    assert flushed == [True]

    # Stale chunk from previous generation must be dropped
    assert pipe.speaker.enqueue(b"\x01" * 64, expected_generation=gen_before) is False


def test_latest_frame_slot_drops_oldest() -> None:
    slot = LatestFrameSlot()
    f1 = CapturedFrame(frame_id=1, jpeg_bytes=b"1", diff=0.1, capture_ms=1.0, encode_ms=1.0)
    f2 = CapturedFrame(frame_id=2, jpeg_bytes=b"2", diff=0.2, capture_ms=1.0, encode_ms=1.0)
    slot.put(f1)
    slot.put(f2)
    assert slot.dropped_count == 1
    assert slot.peek_latest() is f2


async def test_end_to_end_dry_run_loop_overhead_and_trace_ring() -> None:
    cfg = AppConfig()
    assert cfg.safety.dry_run is True
    provider = MockProvider()
    hit = UiaHit(center_x=640, center_y=360, left=600, top=340, right=680, bottom=380, name="OK")
    resolver = AnchorSnapResolver(cfg.grounding, uia_resolver=MockUia(hit))
    executor = MockInputExecutor()
    ks = MockKillSwitch()
    frames = MockFrameSource()

    loop = AgentLoop(
        cfg,
        provider=provider,
        resolver=resolver,
        frame_source=frames,
        kill_switch=ks,
        input_executor=executor,
    )
    await loop.start()
    await loop.poll_capture_once()
    await loop.ingest_audio_chunk(_pcm_chunk(100))

    resp = await loop.handle_tool_call(
        ToolCall(call_id="c1", name="click_anchor", args={"x": 635, "y": 358, "label": "OK button", "window": "Dialog"})
    )
    assert resp["status"] == "dry_run_click"
    assert executor.calls == [(640, 360, True, "OK button")]

    # Destructive action always blocked without explicit confirmation
    dest_resp = await loop.handle_tool_call(
        ToolCall(call_id="c2", name="click_anchor", args={"x": 100, "y": 100, "label": "Delete all files", "window": "Explorer"})
    )
    assert dest_resp["status"] == "blocked_destructive"

    # Kill switch blocks further actions immediately
    ks.aborted = True
    aborted_resp = await loop.handle_tool_call(
        ToolCall(call_id="c3", name="click_anchor", args={"x": 640, "y": 360, "label": "OK button"})
    )
    assert aborted_resp["status"] == "aborted"

    # type_text in dry_run mode never executes SendInput and blocks password entry
    ks.aborted = False
    type_resp = await loop.handle_tool_call(
        ToolCall(call_id="c4", name="type_text", args={"text": "hello notepad", "label": "Editor"})
    )
    assert type_resp["status"] == "dry_run_type"
    assert type_resp["chars_count"] == 13
    pw_resp = await loop.handle_tool_call(
        ToolCall(call_id="c5", name="type_text", args={"text": "hunter2", "label": "Password field"})
    )
    assert pw_resp["status"] == "blocked_destructive"

    # Trace ring stores <= 32 metadata-only entries with < 50 ms local overhead
    for i in range(40):
        loop.record_trace(frame_id=i, capture_ms=2.0, encode_ms=3.0, ws_rtt_ms=10.0, inject_ms=0.5, action={"i": i})
    assert len(loop.trace_ring) == 32
    dumped = loop.dump_traces()
    for entry in dumped:
        assert "jpeg" not in entry
        assert "raw" not in entry
        json.loads(entry["action_json"])
    assert dumped[0]["local_overhead_ms"] < 50.0
    await loop.stop()


async def test_loop_escalates_to_neon_on_second_miss() -> None:
    cfg = AppConfig()
    provider = MockProvider()
    resolver = AnchorSnapResolver(
        cfg.grounding,
        uia_resolver=MockUia(None),
        local_grounder=MockGrounder(LocalSnapPrediction(dx=0, dy=0, confidence=0.2)),
    )
    loop = AgentLoop(cfg, provider=provider, resolver=resolver, frame_source=MockFrameSource())
    await loop.start()
    await loop.poll_capture_once()

    call = ToolCall(call_id="m1", name="click_anchor", args={"x": 500, "y": 300, "label": "Hidden tab", "window": "App"})
    r1 = await loop.handle_tool_call(call)
    assert r1["status"] == "miss_recovery"
    assert provider.escalations == []

    r2 = await loop.handle_tool_call(call)
    assert r2["status"] == "miss_recovery"
    assert r2["escalated_to"] == "gemini-4-neon"
    assert len(provider.recoveries) == 2
    await loop.stop()


async def test_loop_survives_escalation_rate_limit_error() -> None:
    cfg = AppConfig()
    provider = MockProvider()

    async def fail_escalate(**_kwargs):
        raise RuntimeError("Escalation HTTP 429: Too Many Requests")

    provider.escalate = fail_escalate  # type: ignore[method-assign]
    resolver = AnchorSnapResolver(
        cfg.grounding,
        uia_resolver=MockUia(None),
        local_grounder=MockGrounder(LocalSnapPrediction(dx=0, dy=0, confidence=0.1)),
    )
    loop = AgentLoop(cfg, provider=provider, resolver=resolver, frame_source=MockFrameSource())
    await loop.start()
    await loop.poll_capture_once()

    call = ToolCall(call_id="m2", name="click_anchor", args={"x": 400, "y": 300, "label": "Missing icon", "window": "App"})
    await loop.handle_tool_call(call)
    r2 = await loop.handle_tool_call(call)
    assert r2["status"] == "miss_recovery"
    assert "429" in r2["escalation_error"]
    await loop.stop()
