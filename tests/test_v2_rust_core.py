"""Phase 1 v2 native Rust core tests: events, yield, windows, clipboard, UIA diff, Motion VM."""

from __future__ import annotations

import pytest

core = pytest.importorskip("open_skydive_core")


def test_motion_vm_bezier_arc_and_dry_run() -> None:
    bz = core.sample_bezier((0, 0), (50, 100), (150, 100), (200, 0), steps=16)
    assert len(bz) == 17 and bz[0] == (0, 0) and bz[-1] == (200, 0)

    arc = core.sample_arc(100, 100, 50, 50, start_deg=0, end_deg=360, steps=32)
    assert len(arc) == 33 and arc[0] == arc[-1] == (150, 100)

    ops = [
        {"op": "move_to", "x": 100, "y": 100, "duration_ms": 20},
        {"op": "click", "x": 100, "y": 100, "button": "left", "clicks": 1, "mods": ["shift"]},
        {"op": "scroll", "x": 100, "y": 100, "delta_y": -120},
        {"op": "bezier", "p0": (0, 0), "p1": (10, 50), "p2": (90, 50), "p3": (100, 0), "steps": 10},
        {"op": "arc", "cx": 50, "cy": 50, "rx": 20, "ry": 20, "steps": 12},
        {"op": "type_burst", "text": "hi"},
        {"op": "hotkey", "keys": ["ctrl", "z"]},
        {"op": "sleep", "ms": 5},
    ]
    res = core.run_motion_program(ops, dry_run=True, aborted=False)
    assert res.dry_run is True
    assert res.executed is False
    assert res.ops_run == len(ops)
    assert res.status == "dry_run_validated"

    res_abort = core.run_motion_program(ops, dry_run=False, aborted=True)
    assert res_abort.executed is False and res_abort.status == "aborted"

    core.set_yielded(True)
    try:
        res_yield = core.run_motion_program(ops, dry_run=False, aborted=False)
        assert res_yield.executed is False and res_yield.status == "yielded"
    finally:
        core.set_yielded(False)
    assert core.is_yielded() is False


def test_event_watcher_and_human_yield_lifecycle() -> None:
    watcher = core.OsEventWatcher()
    try:
        watcher.clear()
        events = watcher.poll(16)
        assert isinstance(events, list)
    finally:
        watcher.stop()

    monitor = core.HumanYieldMonitor(move_threshold_px=20, grace_ms=150)
    try:
        assert monitor.is_yielded() is False
        monitor.reset()
        assert monitor.is_yielded() is False
    finally:
        monitor.stop()


def test_windows_list_and_uia_diff_callable() -> None:
    wins = core.list_windows()
    assert isinstance(wins, list)

    engine = core.UiaDiffEngine()
    diff = engine.capture_and_diff(None, max_nodes=32)
    assert isinstance(diff.compact_text, str)
    assert "unchanged:" in diff.compact_text
    engine.reset()


def test_clipboard_roundtrip() -> None:
    prev = core.clipboard_get_text()
    sentinel = "open-skydive-v2-clipboard-check"
    try:
        assert core.clipboard_set_text(sentinel) is True
        assert core.clipboard_get_text() == sentinel
    finally:
        core.clipboard_set_text(prev)
