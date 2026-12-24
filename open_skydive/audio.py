"""Fixed-size PCM ring buffer, lightweight energy VAD, and <20 ms barge-in speaker queue.

Hard Condition #4 & #5:
- 2-second circular audio buffer at 16 kHz mono int16 PCM (64,000 bytes = 62.5 KB).
- 640 bytes per 20 ms chunk (320 int16 samples).
- Instant barge-in: flushing the speaker queue takes < 20 ms.
"""

from __future__ import annotations

import array
import math
import threading
import time
from collections import deque
from dataclasses import dataclass
from typing import Callable

SAMPLE_RATE_HZ = 16_000
PLAYBACK_RATE_HZ = 24_000
CHUNK_MS = 20
BYTES_PER_SAMPLE = 2
CHUNK_SAMPLES = (SAMPLE_RATE_HZ * CHUNK_MS) // 1000  # 320
CHUNK_BYTES = CHUNK_SAMPLES * BYTES_PER_SAMPLE  # 640
RING_SECONDS = 2
RING_CAPACITY_BYTES = SAMPLE_RATE_HZ * BYTES_PER_SAMPLE * RING_SECONDS  # 64,000 (62.5 KB)


class PcmRingBuffer:
    """Fixed-capacity circular buffer overwritten in place (zero per-chunk heap growth)."""

    def __init__(self, capacity_bytes: int = RING_CAPACITY_BYTES) -> None:
        if capacity_bytes <= 0 or capacity_bytes % BYTES_PER_SAMPLE != 0:
            raise ValueError("capacity_bytes must be a positive multiple of 2")
        self._buf = bytearray(capacity_bytes)
        self._cap = capacity_bytes
        self._write_pos = 0
        self._size = 0
        self._total_written = 0
        self._lock = threading.Lock()

    @property
    def capacity_bytes(self) -> int:
        return self._cap

    @property
    def size_bytes(self) -> int:
        with self._lock:
            return self._size

    @property
    def total_written_bytes(self) -> int:
        with self._lock:
            return self._total_written

    def write(self, pcm_bytes: bytes | bytearray | memoryview) -> int:
        """Write PCM bytes into the ring buffer, overwriting oldest bytes if full."""
        data = memoryview(pcm_bytes)
        n = len(data)
        if n == 0:
            return 0
        with self._lock:
            if n >= self._cap:
                # Keep only the most recent capacity_bytes in place.
                tail = data[n - self._cap :]
                self._buf[:] = tail
                self._write_pos = 0
                self._size = self._cap
                self._total_written += n
                return n

            first = min(n, self._cap - self._write_pos)
            self._buf[self._write_pos : self._write_pos + first] = data[:first]
            rem = n - first
            if rem > 0:
                self._buf[0:rem] = data[first:n]
            self._write_pos = (self._write_pos + n) % self._cap
            self._size = min(self._cap, self._size + n)
            self._total_written += n
            return n

    def read_latest(self, num_bytes: int) -> bytes:
        """Copy the most recent `num_bytes` (clamped to current size) in chronological order."""
        if num_bytes <= 0:
            return b""
        with self._lock:
            count = min(num_bytes, self._size)
            if count == 0:
                return b""
            start = (self._write_pos - count) % self._cap
            if start + count <= self._cap:
                return bytes(self._buf[start : start + count])
            part1 = self._buf[start : self._cap]
            part2 = self._buf[0 : count - len(part1)]
            return bytes(part1) + bytes(part2)

    def clear(self) -> None:
        with self._lock:
            self._write_pos = 0
            self._size = 0


def pcm16_rms(pcm_bytes: bytes | bytearray | memoryview) -> float:
    """Compute normalized RMS energy [0.0, 1.0] for little-endian int16 mono PCM."""
    length = len(pcm_bytes)
    if length < 2:
        return 0.0
    usable = length - (length % 2)
    samples = array.array("h")
    samples.frombytes(bytes(pcm_bytes[:usable]))
    if not samples:
        return 0.0
    acc = 0.0
    for s in samples:
        acc += float(s) * float(s)
    return math.sqrt(acc / len(samples)) / 32768.0


@dataclass(slots=True)
class VadResult:
    is_speech: bool
    speech_started: bool
    rms: float


class EnergyVad:
    """Lightweight deterministic energy VAD with hangover frames for barge-in."""

    def __init__(
        self,
        threshold: float = 0.005,
        onset_frames: int = 2,
        hangover_frames: int = 10,
    ) -> None:
        self.threshold = threshold
        self.onset_frames = max(1, onset_frames)
        self.hangover_frames = max(0, hangover_frames)
        self._above_streak = 0
        self._hangover = 0
        self._in_speech = False

    def process(self, pcm_chunk: bytes | bytearray | memoryview) -> VadResult:
        rms = pcm16_rms(pcm_chunk)
        was_speech = self._in_speech
        if rms >= self.threshold:
            self._above_streak += 1
            if self._above_streak >= self.onset_frames:
                self._in_speech = True
                self._hangover = self.hangover_frames
        else:
            self._above_streak = 0
            if self._in_speech:
                if self._hangover > 0:
                    self._hangover -= 1
                else:
                    self._in_speech = False
        return VadResult(
            is_speech=self._in_speech,
            speech_started=(self._in_speech and not was_speech),
            rms=rms,
        )

    def reset(self) -> None:
        self._above_streak = 0
        self._hangover = 0
        self._in_speech = False


class SpeakerQueue:
    """Bounded playback queue supporting sub-20 ms barge-in flush."""

    def __init__(
        self,
        sample_rate_hz: int = PLAYBACK_RATE_HZ,
        max_chunks: int = 250,
        on_flush: Callable[[], None] | None = None,
    ) -> None:
        self.sample_rate_hz = sample_rate_hz
        self._queue: deque[bytes] = deque(maxlen=max_chunks)
        self._lock = threading.Lock()
        self._on_flush = on_flush
        self._playing = False
        self._generation = 0
        self._dropped_chunks = 0

    @property
    def generation(self) -> int:
        with self._lock:
            return self._generation

    @property
    def is_playing(self) -> bool:
        with self._lock:
            return self._playing or bool(self._queue)

    @property
    def pending_chunks(self) -> int:
        with self._lock:
            return len(self._queue)

    def set_playing(self, playing: bool) -> None:
        with self._lock:
            self._playing = playing

    def enqueue(self, pcm_chunk: bytes, expected_generation: int | None = None) -> bool:
        """Enqueue a playback chunk. Drops stale chunks from a pre-flush generation."""
        if not pcm_chunk:
            return False
        with self._lock:
            if expected_generation is not None and expected_generation != self._generation:
                self._dropped_chunks += 1
                return False
            self._queue.append(pcm_chunk)
            self._playing = True
            return True

    def pop_next(self) -> bytes | None:
        with self._lock:
            if not self._queue:
                self._playing = False
                return None
            return self._queue.popleft()

    def flush(self) -> float:
        """Flush all pending audio immediately. Returns elapsed flush time in milliseconds."""
        t0 = time.perf_counter()
        with self._lock:
            self._queue.clear()
            self._playing = False
            self._generation += 1
        if self._on_flush is not None:
            self._on_flush()
        return (time.perf_counter() - t0) * 1000.0


class AudioPipeline:
    """Combines the 2-second capture ring buffer, energy VAD, and barge-in speaker queue."""

    def __init__(
        self,
        *,
        vad_barge_in: bool = True,
        vad_threshold: float = 0.025,
        chunk_bytes: int = CHUNK_BYTES,
        playback_rate_hz: int = PLAYBACK_RATE_HZ,
        on_flush: Callable[[], None] | None = None,
    ) -> None:
        self.vad_barge_in = vad_barge_in
        self.chunk_bytes = chunk_bytes
        self.ring = PcmRingBuffer()
        self.vad = EnergyVad(threshold=vad_threshold)
        self.speaker = SpeakerQueue(sample_rate_hz=playback_rate_hz, on_flush=on_flush)
        self.last_flush_ms: float | None = None
        self.barge_in_count: int = 0

    def ingest_mic_chunk(self, pcm_chunk: bytes) -> tuple[VadResult, bool]:
        """Write a mic chunk to the fixed ring buffer and trigger barge-in flush if needed.

        Returns (vad_result, did_barge_in).
        """
        self.ring.write(pcm_chunk)
        vad_res = self.vad.process(pcm_chunk)
        did_barge_in = False
        if self.vad_barge_in and vad_res.is_speech and self.speaker.is_playing:
            self.last_flush_ms = self.speaker.flush()
            self.barge_in_count += 1
            did_barge_in = True
        return vad_res, did_barge_in
