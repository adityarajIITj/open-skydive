"""Phase 4 tests: Context Graph, Action Ledger & Undo, Compiled Skills, Automations."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from open_skydive.automations import AutomationRule, AutomationsDaemon
from open_skydive.capabilities import CapabilityGrant
from open_skydive.context_graph import CrossAppContextGraph
from open_skydive.ledger import ActionLedger
from open_skydive.skills import (
    SkillRecorder,
    SkillStore,
    compute_patch_hash,
    replay_skill,
)


def _node(
    *,
    aid: str = "",
    ctype: str = "Button",
    name: str = "",
    parent: str = "",
    rect: tuple[int, int, int, int] = (0, 0, 100, 40),
    fp: str = "",
    offscreen: bool = False,
) -> SimpleNamespace:
    l, t, r, b = rect
    return SimpleNamespace(
        automation_id=aid,
        control_type=ctype,
        name=name,
        parent_name=parent,
        left=l,
        top=t,
        right=r,
        bottom=b,
        fingerprint=fp,
        is_offscreen=offscreen,
    )


def _fake_secret() -> str:
    # Zero-entropy synthetic key so secret scanners never flag unit-test fixtures.
    return "sk-" + ("x" * 24)


def test_context_graph_links_redacts_and_resolves_references() -> None:
    g = CrossAppContextGraph(max_nodes=10, ttl_seconds=60)
    w1 = g.record_window(101, "Budget.xlsx - Excel", app="Excel", timestamp_ms=1000)
    g.record_file(r"C:\Users\demo\report.pdf", action="saved", timestamp_ms=1100)
    g.record_url("https://mail.example.com/compose", title="Compose Mail", timestamp_ms=1200)
    clip = g.record_clipboard(_fake_secret(), timestamp_ms=1300)

    assert clip.value == "[REDACTED]"
    assert clip.metadata["redacted"] is True
    assert w1.kind == "window"
    assert g.resolve_reference("attach the file I just saved", now_ms=2000).value.endswith("report.pdf")
    assert g.resolve_reference("to the tab I opened", now_ms=2000).label == "Compose Mail"
    assert g.resolve_reference("what I copied", now_ms=2000).value == "[REDACTED]"
    assert len(g.edges) >= 3

    # TTL expiration prunes stale entries cleanly.
    assert g.recent(now_ms=100_000) == []
    g.clear()
    assert g.summary_lines(now_ms=2000) == []


def test_action_ledger_undo_dry_run_and_secret_scrubbing() -> None:
    ledger = ActionLedger(maxlen=5)
    ledger.record("type_text", "Typed heading", hwnd=10, undo_kind="hotkey_undo")
    ledger.record(
        "clipboard_set",
        "Replaced clipboard",
        undo_kind="restore_clipboard",
        undo_payload={"previous_text": "hello world"},
    )
    ledger.record(
        "clipboard_set",
        "Secret clipboard skipped",
        undo_kind="restore_clipboard",
        undo_payload={"previous_text": _fake_secret()},
    )
    ledger.record("open_app", "Opened Notepad", hwnd=99, undo_kind="close_window")

    # Secret-shaped clipboard snapshot must be downgraded so zero secrets persist.
    assert ledger.recent(4)[1].undo_kind == "none"

    dry = ledger.undo_last(4, dry_run=True)
    assert [r.undo_kind for r in dry] == ["close_window", "none", "restore_clipboard", "hotkey_undo"]
    assert all(not r.executed for r in dry)

    # Live undo against a minimal fake core.
    calls: list[tuple[str, object]] = []

    class FakeCore:
        def manage_window(self, hwnd: int, action: str, *_args: int) -> bool:
            calls.append(("manage_window", (hwnd, action)))
            return True

        def clipboard_set_text(self, text: str) -> bool:
            calls.append(("clipboard_set_text", text))
            return True

        def focus_window(self, hwnd: int) -> bool:
            calls.append(("focus_window", hwnd))
            return True

        def press_hotkey(self, keys: list[str], **_kw: object) -> SimpleNamespace:
            calls.append(("press_hotkey", keys))
            return SimpleNamespace(executed=True)

    live = ledger.undo_last(4, dry_run=False, core=FakeCore())
    assert live[0].executed is True and ("manage_window", (99, "close")) in calls
    assert live[1].executed is False  # secret-scrubbed entry
    assert live[2].executed is True and ("clipboard_set_text", "hello world") in calls
    assert live[3].executed is True and ("press_hotkey", ["ctrl", "z"]) in calls


def test_watch_once_skill_self_heals_after_move_and_dpi_scale(tmp_path: Path) -> None:
    # Original 100% DPI window at (100, 100, 900, 700)
    orig_rect = (100, 100, 900, 700)
    save_btn = _node(
        aid="btnSave",
        ctype="Button",
        name="Save Document",
        parent="Toolbar",
        rect=(760, 120, 860, 160),
        fp="fp-save-1",
    )
    rec = SkillRecorder()
    rec.record_step(
        "click",
        {"button": "left"},
        target_node=save_btn,
        win_rect=orig_rect,
        window_title_pattern="Editor",
        patch_rgba=b"\x01\x02\x03" * 8,
        note="Click Save",
    )
    assert compute_patch_hash(b"\x01\x02\x03" * 8) == rec.steps[0].selector.patch_hash
    skill = rec.compile("save_doc", "Save Document", description="Clicks toolbar save button")
    assert set(skill.capabilities) == {"mouse", "ui_read"}

    # Roundtrip persistence with zero secrets.
    store = SkillStore(tmp_path / "skills")
    saved_path = store.save(skill)
    assert saved_path.exists()
    loaded = store.load("save_doc")
    assert loaded.skill_id == "save_doc"

    # Moved + 150% DPI-scaled window! Same relative coordinates, new absolute position.
    moved_rect = (400, 250, 1600, 1150)  # 1200x900
    moved_save = _node(
        aid="btnSave",
        ctype="Button",
        name="Save Document",
        parent="Toolbar",
        rect=(1390, 280, 1540, 340),  # center = (1465, 310)
        fp="fp-save-1",
    )
    distractor = _node(aid="btnCancel", ctype="Button", name="Cancel", parent="Toolbar", rect=(1200, 280, 1340, 340))

    dispatched: list[tuple[str, dict[str, object], bool]] = []
    res = replay_skill(
        loaded,
        grant=CapabilityGrant({"mouse", "ui_read"}),
        dry_run=True,
        uia_snapshot_fn=lambda: ([distractor, moved_save], moved_rect),
        dispatch_fn=lambda tool, args, dry: dispatched.append((tool, args, dry)),
    )
    assert res.ok is True
    assert res.status == "dry_run_ok"
    assert res.tokens_used == 0
    assert dispatched == [("click", {"button": "left", "x": 1465, "y": 310}, True)]

    # Capability gate blocks unauthorized replay.
    denied = replay_skill(loaded, grant=CapabilityGrant({"ui_read"}), dry_run=True)
    assert denied.ok is False and denied.status == "denied_capabilities"

    # Drift triggers clean escalation when the button disappears.
    drifted = replay_skill(
        loaded,
        grant=CapabilityGrant({"mouse", "ui_read"}),
        dry_run=True,
        uia_snapshot_fn=lambda: ([distractor], moved_rect),
    )
    assert drifted.ok is False
    assert drifted.status == "escalate_needed"
    assert drifted.failed_step_index == 0

    # Secret rejection on save.
    bad_rec = SkillRecorder()
    with pytest.raises(ValueError, match="Secret-shaped"):
        bad_rec.record_step("type_text", {"text": _fake_secret()})


def test_automations_daemon_filters_cooldown_and_abort() -> None:
    rec = SkillRecorder()
    rec.record_step("press_hotkey", {"keys": ["escape"]}, note="Dismiss dialog")
    skill = rec.compile("dismiss_popup", "Dismiss Popup")

    dispatched: list[str] = []
    aborted = {"flag": False}
    daemon = AutomationsDaemon(
        skills={skill.skill_id: skill},
        dispatch_fn=lambda tool, _args, _dry: dispatched.append(tool),
        aborted_fn=lambda: aborted["flag"],
    )
    daemon.add_rule(
        AutomationRule(
            rule_id="auto_dismiss_nag",
            skill_id="dismiss_popup",
            event_kind="dialog_popped",
            title_contains="update",
            cooldown_ms=5000,
            dry_run=True,
            grant=CapabilityGrant({"keyboard"}),
        )
    )

    ev_miss = SimpleNamespace(kind="window_opened", title="Notepad", class_name="Notepad")
    ev_hit = SimpleNamespace(kind="dialog_popped", title="Software Update Available", class_name="#32770")

    assert daemon.process_events([ev_miss], now_ms=1000) == []
    fired = daemon.process_events([ev_hit], now_ms=1000)
    assert len(fired) == 1
    assert fired[0].result.ok is True
    assert fired[0].result.tokens_used == 0
    assert dispatched == ["press_hotkey"]

    # Cooldown suppresses duplicate trigger inside 5000 ms.
    assert daemon.process_events([ev_hit], now_ms=2500) == []
    # Fires again after cooldown expires.
    assert len(daemon.process_events([ev_hit], now_ms=7000)) == 1

    # Abort/yield gate blocks further automation runs immediately.
    aborted["flag"] = True
    assert daemon.process_events([ev_hit], now_ms=20000) == []
    assert len(daemon.history) == 2
