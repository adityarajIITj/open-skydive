"""1-click auto-calibrated ambient noise floor for `EnergyVad`."""

from __future__ import annotations

import math
from dataclasses import dataclass

from open_skydive.audio import CHUNK_BYTES, EnergyVad, pcm16_rms


@dataclass(frozen=True, slots=True)
class VadCalibrationResult:
    ambient_rms_p50: float
    ambient_rms_p90: float
    recommended_threshold: float
    chunks_sampled: int
    estimated_snr_margin: float


def _percentile(sorted_vals: list[float], pct: float) -> float:
    if not sorted_vals:
        return 0.0
    if len(sorted_vals) == 1:
        return sorted_vals[0]
    pos = (len(sorted_vals) - 1) * max(0.0, min(1.0, pct))
    lo = int(math.floor(pos))
    hi = min(len(sorted_vals) - 1, lo + 1)
    frac = pos - lo
    return sorted_vals[lo] * (1.0 - frac) + sorted_vals[hi] * frac


def calibrate_noise_floor(
    pcm_samples: bytes | bytearray | memoryview,
    *,
    chunk_bytes: int = CHUNK_BYTES,
    multiplier: float = 2.8,
    min_threshold: float = 0.008,
    max_threshold: float = 0.085,
) -> VadCalibrationResult:
    """Measure ambient room noise from int16 PCM bytes and return a safe VAD threshold."""
    if chunk_bytes <= 0 or chunk_bytes % 2 != 0:
        raise ValueError("chunk_bytes must be a positive even integer")
    data = memoryview(pcm_samples)
    rms_values: list[float] = []
    for offset in range(0, len(data) - chunk_bytes + 1, chunk_bytes):
        rms_values.append(pcm16_rms(data[offset : offset + chunk_bytes]))
    if not rms_values:
        rms_values.append(pcm16_rms(data))

    rms_values.sort()
    p50 = _percentile(rms_values, 0.50)
    p90 = _percentile(rms_values, 0.90)
    raw_threshold = max(p90 * multiplier, p50 + 0.006)
    clamped = max(min_threshold, min(max_threshold, raw_threshold))
    snr = (clamped / p90) if p90 > 1e-6 else 10.0

    return VadCalibrationResult(
        ambient_rms_p50=round(p50, 6),
        ambient_rms_p90=round(p90, 6),
        recommended_threshold=round(clamped, 5),
        chunks_sampled=len(rms_values),
        estimated_snr_margin=round(snr, 2),
    )


def apply_calibration(vad: EnergyVad, calibration: VadCalibrationResult) -> float:
    """Update an existing `EnergyVad` instance in place and return the applied threshold."""
    vad.threshold = calibration.recommended_threshold
    vad.reset()
    return vad.threshold
