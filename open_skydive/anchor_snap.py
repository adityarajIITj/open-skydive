"""Anchor-snap resolver: Tier-1 UIA -> Tier-2 stateless 256x256 local snap -> crosshair recovery.

Hard Condition #8:
- Local grounding runs ONE forward pass on a 256x256 crop around Gemini's rough (x, y) anchor.
- Hard 150 ms timeout, min_conf = 0.55, max_snap_px = 48.
- Zero chat history or retries inside the local worker.
- Pre-click 64x64 patch drift check (default threshold 0.04).
- 2-try loop breaker keyed on (window, label, quantized_xy) escalating to gemini-4-neon.
"""

from __future__ import annotations

import asyncio
import io
import math
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Protocol

from PIL import Image, ImageDraw

from open_skydive.config import GroundingConfig


@dataclass(frozen=True, slots=True)
class UiaHit:
    center_x: int
    center_y: int
    left: int
    top: int
    right: int
    bottom: int
    name: str = ""
    control_type: str = ""
    elapsed_ms: float = 0.0


@dataclass(frozen=True, slots=True)
class LocalSnapPrediction:
    """Output of a single stateless forward pass from GUI-Actor-2B / OmniParser v2."""

    dx: float
    dy: float
    confidence: float


class UiaResolverProtocol(Protocol):
    def hit_test(self, x: int, y: int) -> UiaHit | None: ...


class LocalGrounderProtocol(Protocol):
    """Stateless single-pass local grounder on a 256x256 RGB/RGBA crop."""

    def predict(self, crop_rgba: bytes, width: int, height: int, label: str) -> LocalSnapPrediction: ...


@dataclass(frozen=True, slots=True)
class ResolutionResult:
    status: str  # "uia_hit" | "local_snap" | "miss_recovery" | "stale_patch_abort"
    x: int
    y: int
    anchor_x: int
    anchor_y: int
    confidence: float
    snap_distance_px: float
    elapsed_ms: float
    reason: str = ""
    uia_name: str = ""
    recovery_crop_png: bytes | None = None
    drift_score: float | None = None
    escalate: bool = False
    attempts_on_target: int = 0
    metadata: dict[str, Any] = field(default_factory=dict)

    @property
    def can_click(self) -> bool:
        return self.status in ("uia_hit", "local_snap")


def compute_patch_drift(patch_a_rgba: bytes, patch_b_rgba: bytes) -> float:
    """Mean absolute normalized luma difference in [0.0, 1.0] for equal-sized RGBA patches."""
    if len(patch_a_rgba) != len(patch_b_rgba):
        raise ValueError("Patch buffers must have identical byte length")
    if len(patch_a_rgba) == 0 or len(patch_a_rgba) % 4 != 0:
        raise ValueError("Patch buffers must be non-empty RGBA")
    pixels = len(patch_a_rgba) // 4
    total = 0.0
    for i in range(0, len(patch_a_rgba), 4):
        ya = 0.299 * patch_a_rgba[i] + 0.587 * patch_a_rgba[i + 1] + 0.114 * patch_a_rgba[i + 2]
        yb = 0.299 * patch_b_rgba[i] + 0.587 * patch_b_rgba[i + 1] + 0.114 * patch_b_rgba[i + 2]
        total += abs(ya - yb)
    return (total / pixels) / 255.0


def render_crosshair_recovery_png(
    crop_rgba: bytes,
    width: int,
    height: int,
    *,
    crosshair_x: int | None = None,
    crosshair_y: int | None = None,
) -> bytes:
    """Draw a high-contrast red crosshair on the 256x256 crop and encode as PNG."""
    if len(crop_rgba) != width * height * 4:
        img = Image.new("RGBA", (width, height), (24, 24, 28, 255))
    else:
        img = Image.frombytes("RGBA", (width, height), crop_rgba).copy()

    cx = width // 2 if crosshair_x is None else max(0, min(width - 1, crosshair_x))
    cy = height // 2 if crosshair_y is None else max(0, min(height - 1, crosshair_y))
    draw = ImageDraw.Draw(img)
    red = (255, 40, 40, 255)
    white = (255, 255, 255, 220)
    # Outer halo + crisp red crosshair + center dot
    draw.ellipse((cx - 14, cy - 14, cx + 14, cy + 14), outline=white, width=3)
    draw.ellipse((cx - 14, cy - 14, cx + 14, cy + 14), outline=red, width=2)
    draw.line((cx - 24, cy, cx - 5, cy), fill=red, width=2)
    draw.line((cx + 5, cy, cx + 24, cy), fill=red, width=2)
    draw.line((cx, cy - 24, cx, cy - 5), fill=red, width=2)
    draw.line((cx, cy + 5, cx, cy + 24), fill=red, width=2)
    draw.ellipse((cx - 2, cy - 2, cx + 2, cy + 2), fill=red)

    buf = io.BytesIO()
    img.convert("RGB").save(buf, format="PNG")
    return buf.getvalue()


class RetryLoopBreaker:
    """Tracks failures per (window, label, quantized_xy) and triggers escalation at limit."""

    def __init__(self, max_retries_per_target: int = 2, xy_bucket_px: int = 24) -> None:
        self.max_retries_per_target = max_retries_per_target
        self.xy_bucket_px = max(1, xy_bucket_px)
        self._failures: dict[tuple[str, str, int, int], int] = {}

    def _key(self, window: str, label: str, x: int, y: int) -> tuple[str, str, int, int]:
        return (
            window.strip().lower(),
            label.strip().lower(),
            x // self.xy_bucket_px,
            y // self.xy_bucket_px,
        )

    def record_failure(self, window: str, label: str, x: int, y: int) -> tuple[int, bool]:
        key = self._key(window, label, x, y)
        count = self._failures.get(key, 0) + 1
        self._failures[key] = count
        return count, count >= self.max_retries_per_target

    def record_success(self, window: str, label: str, x: int, y: int) -> None:
        self._failures.pop(self._key(window, label, x, y), None)

    def failure_count(self, window: str, label: str, x: int, y: int) -> int:
        return self._failures.get(self._key(window, label, x, y), 0)

    def reset(self) -> None:
        self._failures.clear()


class AnchorSnapResolver:
    """Deterministic anchor-to-target resolver with strict timeout, radius, and drift guards."""

    def __init__(
        self,
        config: GroundingConfig | None = None,
        *,
        uia_resolver: UiaResolverProtocol | None = None,
        local_grounder: LocalGrounderProtocol | None = None,
        grounding_mode: str = "local",
        drift_fn: Callable[[bytes, bytes], float] = compute_patch_drift,
    ) -> None:
        self.config = config if config is not None else GroundingConfig()
        self.uia_resolver = uia_resolver
        self.local_grounder = local_grounder
        self.grounding_mode = grounding_mode
        self._drift_fn = drift_fn
        self.loop_breaker = RetryLoopBreaker(max_retries_per_target=self.config.max_retries_per_target)

    async def resolve(
        self,
        *,
        anchor_x: int,
        anchor_y: int,
        label: str,
        window: str = "",
        crop_256_rgba: bytes | None = None,
        expected_patch_64_rgba: bytes | None = None,
        current_patch_64_rgba: bytes | None = None,
    ) -> ResolutionResult:
        t0 = time.perf_counter()
        patch_sz = self.config.patch_size_px
        crop = crop_256_rgba if crop_256_rgba is not None else b""

        # Tier-1: Fast UIA bounding-box hit test (< 1 ms, 0 VRAM).
        if self.uia_resolver is not None:
            hit = self.uia_resolver.hit_test(anchor_x, anchor_y)
            if hit is not None and (hit.left <= anchor_x <= hit.right) and (hit.top <= anchor_y <= hit.bottom):
                dist = math.hypot(hit.center_x - anchor_x, hit.center_y - anchor_y)
                drift = self._check_drift(expected_patch_64_rgba, current_patch_64_rgba)
                if drift is not None and drift > self.config.patch_drift_threshold:
                    count, esc = self.loop_breaker.record_failure(window, label, anchor_x, anchor_y)
                    return ResolutionResult(
                        status="stale_patch_abort",
                        x=hit.center_x,
                        y=hit.center_y,
                        anchor_x=anchor_x,
                        anchor_y=anchor_y,
                        confidence=0.0,
                        snap_distance_px=dist,
                        elapsed_ms=(time.perf_counter() - t0) * 1000.0,
                        reason=f"64x64 patch drift {drift:.4f} > {self.config.patch_drift_threshold:.4f}",
                        uia_name=hit.name,
                        drift_score=drift,
                        escalate=esc,
                        attempts_on_target=count,
                    )
                self.loop_breaker.record_success(window, label, anchor_x, anchor_y)
                return ResolutionResult(
                    status="uia_hit",
                    x=hit.center_x,
                    y=hit.center_y,
                    anchor_x=anchor_x,
                    anchor_y=anchor_y,
                    confidence=1.0,
                    snap_distance_px=dist,
                    elapsed_ms=(time.perf_counter() - t0) * 1000.0,
                    reason="Tier-1 UIA bounding-box match",
                    uia_name=hit.name,
                    drift_score=drift,
                )

        # Tier-2: Single stateless local grounding forward pass on 256x256 crop.
        if self.grounding_mode == "local" and self.local_grounder is not None and len(crop) == patch_sz * patch_sz * 4:
            timeout_s = self.config.timeout_ms / 1000.0
            try:
                pred = await asyncio.wait_for(
                    asyncio.to_thread(self.local_grounder.predict, crop, patch_sz, patch_sz, label),
                    timeout=timeout_s,
                )
            except asyncio.TimeoutError:
                return self._miss_recovery(
                    t0=t0,
                    anchor_x=anchor_x,
                    anchor_y=anchor_y,
                    label=label,
                    window=window,
                    crop=crop,
                    patch_sz=patch_sz,
                    reason=f"Local grounder timed out after {self.config.timeout_ms} ms",
                    confidence=0.0,
                    dist=0.0,
                )
            except Exception as exc:
                return self._miss_recovery(
                    t0=t0,
                    anchor_x=anchor_x,
                    anchor_y=anchor_y,
                    label=label,
                    window=window,
                    crop=crop,
                    patch_sz=patch_sz,
                    reason=f"Local grounder error: {exc}",
                    confidence=0.0,
                    dist=0.0,
                )

            dist = math.hypot(pred.dx, pred.dy)
            if pred.confidence < self.config.min_confidence:
                return self._miss_recovery(
                    t0=t0,
                    anchor_x=anchor_x,
                    anchor_y=anchor_y,
                    label=label,
                    window=window,
                    crop=crop,
                    patch_sz=patch_sz,
                    reason=f"Low confidence {pred.confidence:.3f} < {self.config.min_confidence:.3f}",
                    confidence=pred.confidence,
                    dist=dist,
                )

            if dist > self.config.max_snap_px:
                return self._miss_recovery(
                    t0=t0,
                    anchor_x=anchor_x,
                    anchor_y=anchor_y,
                    label=label,
                    window=window,
                    crop=crop,
                    patch_sz=patch_sz,
                    reason=f"Snap distance {dist:.1f} px > {self.config.max_snap_px} px cap",
                    confidence=pred.confidence,
                    dist=dist,
                )

            target_x = int(round(anchor_x + pred.dx))
            target_y = int(round(anchor_y + pred.dy))
            drift = self._check_drift(expected_patch_64_rgba, current_patch_64_rgba)
            if drift is not None and drift > self.config.patch_drift_threshold:
                count, esc = self.loop_breaker.record_failure(window, label, anchor_x, anchor_y)
                return ResolutionResult(
                    status="stale_patch_abort",
                    x=target_x,
                    y=target_y,
                    anchor_x=anchor_x,
                    anchor_y=anchor_y,
                    confidence=pred.confidence,
                    snap_distance_px=dist,
                    elapsed_ms=(time.perf_counter() - t0) * 1000.0,
                    reason=f"64x64 patch drift {drift:.4f} > {self.config.patch_drift_threshold:.4f}",
                    drift_score=drift,
                    escalate=esc,
                    attempts_on_target=count,
                )

            self.loop_breaker.record_success(window, label, anchor_x, anchor_y)
            return ResolutionResult(
                status="local_snap",
                x=target_x,
                y=target_y,
                anchor_x=anchor_x,
                anchor_y=anchor_y,
                confidence=pred.confidence,
                snap_distance_px=dist,
                elapsed_ms=(time.perf_counter() - t0) * 1000.0,
                reason="Tier-2 stateless local snap",
                drift_score=drift,
            )

        # Fallback: UIA miss and no valid local grounding -> crosshair recovery crop for Gemini.
        reason = (
            "Grounding mode is cloud; returning crosshair crop"
            if self.grounding_mode == "cloud"
            else "UIA miss and no local grounder available"
        )
        return self._miss_recovery(
            t0=t0,
            anchor_x=anchor_x,
            anchor_y=anchor_y,
            label=label,
            window=window,
            crop=crop,
            patch_sz=patch_sz,
            reason=reason,
            confidence=0.0,
            dist=0.0,
        )

    def _check_drift(
        self,
        expected_patch_64_rgba: bytes | None,
        current_patch_64_rgba: bytes | None,
    ) -> float | None:
        if expected_patch_64_rgba is None or current_patch_64_rgba is None:
            return None
        return self._drift_fn(expected_patch_64_rgba, current_patch_64_rgba)

    def _miss_recovery(
        self,
        *,
        t0: float,
        anchor_x: int,
        anchor_y: int,
        label: str,
        window: str,
        crop: bytes,
        patch_sz: int,
        reason: str,
        confidence: float,
        dist: float,
    ) -> ResolutionResult:
        count, esc = self.loop_breaker.record_failure(window, label, anchor_x, anchor_y)
        png = render_crosshair_recovery_png(crop, patch_sz, patch_sz)
        return ResolutionResult(
            status="miss_recovery",
            x=anchor_x,
            y=anchor_y,
            anchor_x=anchor_x,
            anchor_y=anchor_y,
            confidence=confidence,
            snap_distance_px=dist,
            elapsed_ms=(time.perf_counter() - t0) * 1000.0,
            reason=reason,
            recovery_crop_png=png,
            escalate=esc,
            attempts_on_target=count,
        )
