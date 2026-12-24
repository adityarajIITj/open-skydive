"""Tests for the CLI adapters and offline diagnostics entrypoint."""

from __future__ import annotations

import open_skydive_core as core

from open_skydive.__main__ import NativeCaptureAdapter, NativeInputAdapter, NativeUiaAdapter, main
from open_skydive.config import AppConfig


def test_native_adapters_dry_run_and_patch() -> None:
    ks = core.KillSwitch(double_tap_esc=False)
    try:
        cap = NativeCaptureAdapter(core, 1280, 720, 72)
        rgba_cap, jpeg_cap, *_ = cap.buffer_stats()
        assert rgba_cap == 2 * 1280 * 720 * 4
        assert jpeg_cap >= 2 * 90 * 1024
        patch = cap.grab_patch_64(100, 100)
        assert patch is not None and len(patch) == 64 * 64 * 4
        crop = cap.grab_crop_256(100, 100)
        assert crop is not None and len(crop) == 256 * 256 * 4

        uia = NativeUiaAdapter(core)
        hit = uia.hit_test(100, 100)
        assert hit is None or (hit.left <= 100 <= hit.right and hit.top <= 100 <= hit.bottom)

        inp = NativeInputAdapter(core, ks)
        ms = inp.click(120, 120, dry_run=True, label="test")
        assert ms >= 0.0
    finally:
        ks.stop()


def test_cli_check_exits_zero_without_secret_leak(capsys) -> None:
    assert main(["--check"]) == 0
    out = capsys.readouterr().out
    assert "dpi_aware_v2" in out
    assert "overlay_excluded_from_capture" in out
    assert "AIza" not in out
