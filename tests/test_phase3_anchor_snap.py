"""Phase 3 acceptance tests: UIA hit, local snap, 48px cap, timeout, drift abort, crosshair & loop breaker."""

from __future__ import annotations

import time

from open_skydive.anchor_snap import (
    AnchorSnapResolver,
    LocalSnapPrediction,
    UiaHit,
)
from open_skydive.config import GroundingConfig


class FakeUia:
    def __init__(self, hit: UiaHit | None) -> None:
        self._hit = hit

    def hit_test(self, x: int, y: int) -> UiaHit | None:
        return self._hit


class FakeGrounder:
    def __init__(self, pred: LocalSnapPrediction, delay_s: float = 0.0) -> None:
        self._pred = pred
        self._delay_s = delay_s
        self.calls = 0

    def predict(self, crop_rgba: bytes, width: int, height: int, label: str) -> LocalSnapPrediction:
        self.calls += 1
        if self._delay_s > 0:
            time.sleep(self._delay_s)
        return self._pred


def _rgba(size: int, color: tuple[int, int, int, int]) -> bytes:
    return bytes(color) * (size * size)


async def test_uia_hit_takes_priority() -> None:
    hit = UiaHit(center_x=512, center_y=304, left=490, top=290, right=534, bottom=318, name="Save")
    grounder = FakeGrounder(LocalSnapPrediction(dx=5, dy=5, confidence=0.9))
    resolver = AnchorSnapResolver(GroundingConfig(), uia_resolver=FakeUia(hit), local_grounder=grounder)

    res = await resolver.resolve(anchor_x=500, anchor_y=300, label="Save button", window="Editor")
    assert res.status == "uia_hit"
    assert (res.x, res.y) == (512, 304)
    assert res.can_click is True
    assert grounder.calls == 0


async def test_valid_local_snap_within_radius_and_confidence() -> None:
    grounder = FakeGrounder(LocalSnapPrediction(dx=12.0, dy=-9.0, confidence=0.82))
    resolver = AnchorSnapResolver(GroundingConfig(), uia_resolver=FakeUia(None), local_grounder=grounder)

    res = await resolver.resolve(
        anchor_x=400,
        anchor_y=300,
        label="Submit form",
        window="Browser",
        crop_256_rgba=_rgba(256, (40, 40, 45, 255)),
        expected_patch_64_rgba=_rgba(64, (40, 40, 45, 255)),
        current_patch_64_rgba=_rgba(64, (40, 40, 45, 255)),
    )
    assert res.status == "local_snap"
    assert (res.x, res.y) == (412, 291)
    assert res.snap_distance_px == 15.0
    assert grounder.calls == 1


async def test_out_of_radius_rejection_returns_crosshair_png() -> None:
    grounder = FakeGrounder(LocalSnapPrediction(dx=40.0, dy=40.0, confidence=0.95))  # hypot ~= 56.6 > 48
    resolver = AnchorSnapResolver(GroundingConfig(), uia_resolver=FakeUia(None), local_grounder=grounder)

    res = await resolver.resolve(
        anchor_x=400,
        anchor_y=300,
        label="Tiny icon",
        window="IDE",
        crop_256_rgba=_rgba(256, (20, 20, 20, 255)),
    )
    assert res.status == "miss_recovery"
    assert res.can_click is False
    assert res.recovery_crop_png is not None and res.recovery_crop_png.startswith(b"\x89PNG")
    assert "48 px cap" in res.reason
    assert res.escalate is False


async def test_low_confidence_and_2_try_loop_breaker() -> None:
    grounder = FakeGrounder(LocalSnapPrediction(dx=2.0, dy=2.0, confidence=0.40))
    resolver = AnchorSnapResolver(GroundingConfig(max_retries_per_target=2), uia_resolver=FakeUia(None), local_grounder=grounder)
    crop = _rgba(256, (10, 10, 10, 255))

    r1 = await resolver.resolve(anchor_x=100, anchor_y=100, label="Export", window="App", crop_256_rgba=crop)
    assert r1.status == "miss_recovery"
    assert r1.attempts_on_target == 1
    assert r1.escalate is False

    r2 = await resolver.resolve(anchor_x=102, anchor_y=104, label="Export", window="App", crop_256_rgba=crop)
    assert r2.status == "miss_recovery"
    assert r2.attempts_on_target == 2
    assert r2.escalate is True


async def test_local_grounder_timeout_falls_back_to_crosshair() -> None:
    grounder = FakeGrounder(LocalSnapPrediction(dx=1.0, dy=1.0, confidence=0.99), delay_s=0.3)
    resolver = AnchorSnapResolver(GroundingConfig(timeout_ms=60), uia_resolver=FakeUia(None), local_grounder=grounder)

    res = await resolver.resolve(
        anchor_x=200,
        anchor_y=200,
        label="Slow target",
        window="App",
        crop_256_rgba=_rgba(256, (0, 0, 0, 255)),
    )
    assert res.status == "miss_recovery"
    assert "timed out" in res.reason
    assert res.recovery_crop_png is not None


async def test_stale_patch_drift_abort() -> None:
    grounder = FakeGrounder(LocalSnapPrediction(dx=4.0, dy=4.0, confidence=0.95))
    resolver = AnchorSnapResolver(GroundingConfig(), uia_resolver=FakeUia(None), local_grounder=grounder)

    res = await resolver.resolve(
        anchor_x=300,
        anchor_y=300,
        label="Next",
        window="Wizard",
        crop_256_rgba=_rgba(256, (50, 50, 50, 255)),
        expected_patch_64_rgba=_rgba(64, (10, 10, 10, 255)),
        current_patch_64_rgba=_rgba(64, (230, 230, 230, 255)),
    )
    assert res.status == "stale_patch_abort"
    assert res.can_click is False
    assert res.drift_score is not None and res.drift_score > 0.04
