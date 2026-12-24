"""Unit tests for the sounddevice PCM bridge and barge-in residual buffer clearing."""

from __future__ import annotations

import struct

from open_skydive.audio import AudioPipeline, CHUNK_SAMPLES
from open_skydive.audio_io import AudioDeviceBridge


class _FakeStream:
    def __init__(self, **kwargs) -> None:
        self.kwargs = kwargs
        self.started = False
        self.stopped = False
        self.closed = False

    def start(self) -> None:
        self.started = True

    def stop(self) -> None:
        self.stopped = True

    def close(self) -> None:
        self.closed = True


class _FakeSoundDevice:
    def __init__(self) -> None:
        self.streams: list[_FakeStream] = []

    def RawInputStream(self, **kwargs):
        s = _FakeStream(**kwargs)
        self.streams.append(s)
        return s

    def RawOutputStream(self, **kwargs):
        s = _FakeStream(**kwargs)
        self.streams.append(s)
        return s


def test_audio_bridge_output_fill_and_barge_in_clears_residual() -> None:
    pipe = AudioPipeline(vad_barge_in=True)
    fake_sd = _FakeSoundDevice()
    bridge = AudioDeviceBridge(pipe, sd_module=fake_sd)
    bridge.start()
    assert len(fake_sd.streams) == 2
    assert all(s.started for s in fake_sd.streams)

    # Enqueue 100 bytes; pull 40 bytes -> 60 bytes remain in _out_residual
    payload = bytes(range(1, 101))
    pipe.speaker.enqueue(payload)
    out1 = bytearray(40)
    bridge.fill_output_buffer(out1)
    assert bytes(out1) == payload[:40]

    # Loud mic chunks trigger VAD barge-in flush -> must clear residual buffer immediately
    loud = struct.pack(f"<{CHUNK_SAMPLES}h", *([8000] * CHUNK_SAMPLES))
    pipe.ingest_mic_chunk(loud)
    _, barged = pipe.ingest_mic_chunk(loud)
    assert barged is True
    assert pipe.last_flush_ms is not None and pipe.last_flush_ms < 20.0

    # Subsequent speaker fill must be silence (all zeros)
    out2 = bytearray(60)
    bridge.fill_output_buffer(out2)
    assert bytes(out2) == b"\x00" * 60

    bridge.stop()
    assert all(s.stopped and s.closed for s in fake_sd.streams)


async def test_audio_bridge_bounded_queue_drops_oldest_on_backpressure() -> None:
    import asyncio

    pipe = AudioPipeline(vad_barge_in=False)
    fake_sd = _FakeSoundDevice()
    seen: list[bytes] = []

    async def slow_cb(chunk: bytes) -> bool:
        seen.append(chunk)
        await asyncio.sleep(0.05)
        return False

    bridge = AudioDeviceBridge(pipe, on_mic_chunk=slow_cb, max_queued_mic_chunks=2, sd_module=fake_sd)
    bridge.start(asyncio.get_running_loop())
    for i in range(6):
        bridge._enqueue_mic_chunk(bytes([i]) * 16)
    await asyncio.sleep(0.18)
    bridge.stop()
    assert bridge.dropped_mic_callbacks >= 3
    assert len(seen) <= 3
