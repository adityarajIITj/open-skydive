"""Low-latency mic/speaker bridge built on sounddevice (16 kHz in / 24 kHz out, int16 mono).

Hard Conditions #4 & #5:
- Mic reads 20 ms chunks (320 samples / 640 bytes at 16 kHz mono int16).
- Uses a single bounded drop-oldest asyncio.Queue + ONE drain task (zero task storms
  even when the network/provider stalls).
- Speaker callback pulls from AudioPipeline.speaker and clears its tiny residual
  bytearray on barge-in flush so audio stops in < 20 ms.
"""

from __future__ import annotations

import asyncio
import logging
import threading
from typing import Any, Awaitable, Callable

from open_skydive.audio import AudioPipeline, CHUNK_SAMPLES, PLAYBACK_RATE_HZ, SAMPLE_RATE_HZ

logger = logging.getLogger(__name__)

MicChunkCallback = Callable[[bytes], Awaitable[bool]]


def list_input_devices(sd_module: Any = None) -> list[tuple[int, str]]:
    """Return available audio input devices as `(device_index, display_label)` pairs."""
    try:
        sd = sd_module
        if sd is None:
            import sounddevice as sd
        devices = sd.query_devices()
        hostapis = sd.query_hostapis()
    except Exception:
        return []
    out: list[tuple[int, str]] = []
    for idx, d in enumerate(devices):
        if int(d.get("max_input_channels", 0) or 0) <= 0:
            continue
        api_idx = int(d.get("hostapi", 0) or 0)
        api_name = str(hostapis[api_idx].get("name", "")) if 0 <= api_idx < len(hostapis) else ""
        # Skip low-level WDM-KS duplicates when user-friendly MME/DirectSound/WASAPI exist.
        if "wdm-ks" in api_name.lower():
            continue
        out.append((idx, f"[{idx}] {d.get('name', 'Input')} ({api_name})"))
    return out


class AudioDeviceBridge:
    """Connects sounddevice raw PCM streams to AudioPipeline with backpressure safety."""

    def __init__(
        self,
        pipeline: AudioPipeline,
        *,
        on_mic_chunk: MicChunkCallback | None = None,
        sample_rate_hz: int = SAMPLE_RATE_HZ,
        playback_rate_hz: int = PLAYBACK_RATE_HZ,
        chunk_samples: int = CHUNK_SAMPLES,
        max_queued_mic_chunks: int = 25,  # 500 ms cap; drops oldest if congested
        input_device: int | None = None,
        sd_module: Any = None,
    ) -> None:
        self.pipeline = pipeline
        self._on_mic_chunk = on_mic_chunk
        self.sample_rate_hz = sample_rate_hz
        self.playback_rate_hz = playback_rate_hz
        self.chunk_samples = chunk_samples
        self._max_queued = max(1, max_queued_mic_chunks)
        self.input_device = input_device
        self._sd = sd_module

        self._loop: asyncio.AbstractEventLoop | None = None
        self._mic_queue: asyncio.Queue[bytes] | None = None
        self._drain_task: asyncio.Task[None] | None = None
        self._in_stream: Any = None
        self._out_stream: Any = None
        self._out_lock = threading.Lock()
        self._out_residual = bytearray()
        self._running = False
        self.dropped_mic_callbacks = 0

        # Hook speaker flush so any partial in-flight output bytes clear immediately (< 1 ms).
        prev_on_flush = self.pipeline.speaker._on_flush

        def _combined_flush() -> None:
            self.clear_output_residual()
            if prev_on_flush is not None:
                prev_on_flush()

        self.pipeline.speaker._on_flush = _combined_flush

    def clear_output_residual(self) -> None:
        with self._out_lock:
            self._out_residual.clear()

    def _get_sd(self) -> Any:
        if self._sd is None:
            import sounddevice as sd

            self._sd = sd
        return self._sd

    def _enqueue_mic_chunk(self, chunk: bytes) -> None:
        q = self._mic_queue
        if q is None or not self._running:
            return
        if q.full():
            try:
                q.get_nowait()  # Drop oldest chunk instead of growing memory/latency.
                self.dropped_mic_callbacks += 1
            except asyncio.QueueEmpty:
                pass
        try:
            q.put_nowait(chunk)
        except asyncio.QueueFull:
            self.dropped_mic_callbacks += 1

    async def _mic_drain_loop(self) -> None:
        q = self._mic_queue
        cb = self._on_mic_chunk
        if q is None or cb is None:
            return
        try:
            while self._running:
                chunk = await q.get()
                if not self._running:
                    break
                try:
                    await cb(chunk)
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    logger.debug("Mic chunk consumer error: %s", exc)
        except asyncio.CancelledError:
            raise

    def _handle_input_callback(self, indata: Any, frames: int, time_info: Any, status: Any) -> None:
        del frames, time_info
        if status:
            logger.debug("Mic input status: %s", status)
        if not self._running:
            return
        try:
            chunk = bytes(indata)
            if not chunk:
                return
            if self._on_mic_chunk is not None and self._loop is not None and not self._loop.is_closed():
                self._loop.call_soon_threadsafe(self._enqueue_mic_chunk, chunk)
            else:
                self.pipeline.ingest_mic_chunk(chunk)
        except Exception:
            self.dropped_mic_callbacks += 1

    def fill_output_buffer(self, outdata: bytearray | memoryview) -> None:
        """Pull queued 24 kHz PCM bytes into `outdata`, zero-padding on underrun."""
        needed = len(outdata)
        filled = 0
        with self._out_lock:
            while filled < needed:
                if not self._out_residual:
                    nxt = self.pipeline.speaker.pop_next()
                    if not nxt:
                        break
                    self._out_residual.extend(nxt)
                take = min(needed - filled, len(self._out_residual))
                outdata[filled : filled + take] = self._out_residual[:take]
                del self._out_residual[:take]
                filled += take
        if filled < needed:
            outdata[filled:needed] = b"\x00" * (needed - filled)

    def _handle_output_callback(self, outdata: Any, frames: int, time_info: Any, status: Any) -> None:
        del frames, time_info
        if status:
            logger.debug("Speaker output status: %s", status)
        try:
            self.fill_output_buffer(outdata)
        except Exception:
            try:
                outdata[:] = b"\x00" * len(outdata)
            except Exception:
                pass

    def start(self, loop: asyncio.AbstractEventLoop | None = None) -> None:
        if self._running:
            return
        sd = self._get_sd()
        self._loop = loop
        self._running = True
        if loop is not None and self._on_mic_chunk is not None:
            self._mic_queue = asyncio.Queue(maxsize=self._max_queued)
            self._drain_task = loop.create_task(self._mic_drain_loop(), name="audio-mic-drain")
        try:
            self._in_stream = sd.RawInputStream(
                samplerate=self.sample_rate_hz,
                blocksize=self.chunk_samples,
                channels=1,
                dtype="int16",
                device=self.input_device,
                callback=self._handle_input_callback,
            )
            self._out_stream = sd.RawOutputStream(
                samplerate=self.playback_rate_hz,
                blocksize=(self.playback_rate_hz * 20) // 1000,  # 20 ms = 480 samples
                channels=1,
                dtype="int16",
                callback=self._handle_output_callback,
            )
            self._in_stream.start()
            self._out_stream.start()
        except Exception:
            self.stop()
            raise

    def stop(self) -> None:
        self._running = False
        self.clear_output_residual()
        if self._drain_task is not None:
            self._drain_task.cancel()
            self._drain_task = None
        self._mic_queue = None
        for stream_attr in ("_in_stream", "_out_stream"):
            stream = getattr(self, stream_attr)
            if stream is not None:
                try:
                    stream.stop()
                except Exception:
                    pass
                try:
                    stream.close()
                except Exception:
                    pass
                setattr(self, stream_attr, None)
        self._loop = None
