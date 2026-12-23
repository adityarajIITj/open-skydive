"""Phase 2 acceptance tests: native capture buffer budget, kill switch latency, dry-run click."""

from __future__ import annotations

import pytest

core = pytest.importorskip("open_skydive_core")


def test_dpi_awareness_callable() -> None:
    assert isinstance(core.ensure_dpi_aware(), bool)


def test_capture_fixed_memory_and_diff_gating() -> None:
    w, h = 1280, 720
    engine = core.CaptureEngine(w, h, 72)
    rgba_cap, jpeg_cap, frame_id, _diff, _slot, cw, ch = engine.buffer_stats()
    assert (cw, ch) == (w, h)
    # Exact 2x 1280x720x4 = 7,372,800 bytes (~7.04 MB)
    assert rgba_cap == 2 * w * h * 4
    # Pre-allocated fixed JPEG scratch buffers sized safely to libjpeg-turbo worst-case output length
    assert jpeg_cap >= 2 * 90 * 1024
    assert frame_id == 0

    frame_a = bytes([32, 64, 96, 255]) * (w * h)
    res1 = engine.process_rgba_frame(frame_a, 0.015, 1.2)
    assert res1 is not None
    assert res1.frame_id == 1
    assert len(res1.jpeg_bytes) > 0

    # Identical frame should be diff-gated out
    res2 = engine.process_rgba_frame(frame_a, 0.015, 1.0)
    assert res2 is None

    # Changed frame should emit and reuse exact same buffer capacities
    frame_b = bytes([200, 180, 40, 255]) * (w * h)
    res3 = engine.process_rgba_frame(frame_b, 0.015, 1.1)
    assert res3 is not None
    assert res3.frame_id == 2

    rgba_cap2, jpeg_cap2, frame_id2, _diff2, _slot2, _, _ = engine.buffer_stats()
    assert rgba_cap2 == rgba_cap
    assert jpeg_cap2 == jpeg_cap
    assert frame_id2 == 2

    patch64 = engine.grab_patch(640, 360, 64)
    assert len(patch64) == 64 * 64 * 4


def test_capture_handles_high_entropy_frames_over_90kb() -> None:
    """Regression test for the TurboJPEG compress_to_owned cross-CRT heap crash."""
    import os

    w, h = 1280, 720
    engine = core.CaptureEngine(w, h, 72)
    rgba_cap0, jpeg_cap0, *_ = engine.buffer_stats()
    noisy = os.urandom(w * h * 4)
    for _ in range(5):
        res = engine.process_rgba_frame(noisy, 0.0, 0.0)
        assert res is not None
        assert len(res.jpeg_bytes) > 90 * 1024
    rgba_cap1, jpeg_cap1, *_ = engine.buffer_stats()
    assert rgba_cap1 == rgba_cap0
    assert jpeg_cap1 == jpeg_cap0


def test_kill_switch_flips_aborted_under_5ms() -> None:
    ks = core.KillSwitch(double_tap_esc=False)
    try:
        assert ks.is_aborted() is False
        elapsed_ms = ks.trigger_abort()
        assert ks.is_aborted() is True
        assert elapsed_ms < 5.0
        assert ks.pending_cleared_count() >= 1
        ks.reset()
        assert ks.is_aborted() is False
    finally:
        ks.stop()


def test_send_click_dry_run_and_drift_abort() -> None:
    patch_a = bytes([20, 20, 20, 255]) * (64 * 64)
    patch_b = bytes([240, 240, 240, 255]) * (64 * 64)

    res_dry = core.send_click(100, 200, dry_run=True, aborted=False)
    assert res_dry.executed is False
    assert res_dry.dry_run is True

    res_abort = core.send_click(100, 200, dry_run=False, aborted=True)
    assert res_abort.executed is False
    assert "aborted" in res_abort.reason

    res_drift = core.send_click(
        100,
        200,
        expected_patch=patch_a,
        current_patch=patch_b,
        drift_threshold=0.04,
        dry_run=False,
        aborted=False,
    )
    assert res_drift.executed is False
    assert res_drift.drift is not None and res_drift.drift > 0.04
    assert "stale_patch_abort" in res_drift.reason


def test_type_text_dry_run_and_aborted() -> None:
    res_dry = core.type_text("Hello world", dry_run=True, aborted=False)
    assert res_dry.executed is False
    assert res_dry.dry_run is True
    assert res_dry.chars_count == 11

    res_abort = core.type_text("Hello world", dry_run=False, aborted=True)
    assert res_abort.executed is False
    assert "aborted" in res_abort.reason

    res_empty = core.type_text("", dry_run=False, aborted=False)
    assert res_empty.executed is False
    assert res_empty.chars_count == 0


def test_press_hotkey_dry_run_aborted_and_unknown_key() -> None:
    res_dry = core.press_hotkey(["alt", "f4"], dry_run=True, aborted=False)
    assert res_dry.executed is False
    assert res_dry.dry_run is True
    assert res_dry.keys_count == 2

    res_abort = core.press_hotkey(["ctrl", "s"], dry_run=False, aborted=True)
    assert res_abort.executed is False
    assert "aborted" in res_abort.reason

    res_unknown = core.press_hotkey(["ctrl", "not_a_real_key"], dry_run=True, aborted=False)
    assert res_unknown.executed is False
    assert "unknown_key" in res_unknown.reason


def test_drag_path_and_screen_size_dry_run() -> None:
    w, h = core.screen_size()
    assert w > 0 and h > 0

    res_dry = core.drag_path([(100, 100), (200, 200)], button="left", step_delay_ms=1, dry_run=True, aborted=False)
    assert res_dry.executed is False and res_dry.dry_run is True and res_dry.points_count == 2

    res_abort = core.drag_path([(100, 100), (200, 200)], dry_run=False, aborted=True)
    assert res_abort.executed is False and "aborted" in res_abort.reason

    res_short = core.drag_path([(100, 100)], dry_run=True, aborted=False)
    assert res_short.executed is False and "invalid_point_count" in res_short.reason
