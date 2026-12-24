"""Offline CPU INT8 Whisper speech-to-text (`tiny.en`, 0 MB VRAM).

Runs 100% in-process via `faster-whisper` / `ctranslate2` on CPU so your 4 GB
GTX 1650 VRAM stays completely free for Qwen3-VL-2B or OmniParser-v2.0.
Zero temp WAV files written to disk.
"""

from __future__ import annotations

import os
import threading
import time
from pathlib import Path
from typing import Any

DEFAULT_WHISPER_MODEL = "tiny.en"


def whisper_cache_dir() -> Path:
    local_appdata = os.environ.get("LOCALAPPDATA")
    if local_appdata:
        return Path(local_appdata) / "open-skydive" / "models" / "whisper-tiny-en"
    return Path.home() / ".cache" / "open-skydive" / "models" / "whisper-tiny-en"


def pcm16_to_float32_array(pcm_bytes: bytes):
    """Convert little-endian mono int16 PCM bytes directly to normalized float32 ndarray."""
    import numpy as np

    usable = len(pcm_bytes) - (len(pcm_bytes) % 2)
    if usable <= 0:
        return np.zeros((0,), dtype=np.float32)
    return np.frombuffer(pcm_bytes[:usable], dtype="<i2").astype(np.float32) / 32768.0


class LocalWhisperStt:
    """Thread-safe offline CPU Whisper transcriber using in-memory float32 audio."""

    def __init__(
        self,
        model_size: str = DEFAULT_WHISPER_MODEL,
        *,
        compute_type: str = "int8",
        cpu_threads: int = 4,
        model: Any = None,
    ) -> None:
        self.model_size = model_size
        self.compute_type = compute_type
        self.cpu_threads = cpu_threads
        self._lock = threading.Lock()
        self._model = model
        self.last_latency_ms: float | None = None

    def _ensure_loaded(self) -> Any:
        if self._model is not None:
            return self._model
        from faster_whisper import WhisperModel

        cache = whisper_cache_dir()
        cache.mkdir(parents=True, exist_ok=True)
        self._model = WhisperModel(
            self.model_size,
            device="cpu",
            compute_type=self.compute_type,
            cpu_threads=self.cpu_threads,
            download_root=str(cache),
        )
        return self._model

    def transcribe_pcm16(self, pcm_bytes: bytes) -> str:
        """Transcribe 16 kHz mono int16 PCM bytes strictly in memory."""
        audio = pcm16_to_float32_array(pcm_bytes)
        if audio.size < 1600:  # < 100 ms
            return ""
        t0 = time.perf_counter()
        with self._lock:
            model = self._ensure_loaded()
            segments, _info = model.transcribe(
                audio,
                language="en",
                beam_size=1,
                vad_filter=False,
                without_timestamps=True,
            )
            text = " ".join(seg.text.strip() for seg in segments if seg.text and seg.text.strip())
        self.last_latency_ms = (time.perf_counter() - t0) * 1000.0
        return text.strip()
