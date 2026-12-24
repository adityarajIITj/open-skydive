"""Time-Travel Action Ledger & metadata-only Undo journal.

Records executed desktop actions with bounded retention and deterministic
rollback hints (Ctrl+Z, clipboard restore, close spawned window) while
keeping zero raw frames and redacting secrets from all metadata.
"""

from __future__ import annotations

import time
from collections import deque
from dataclasses import dataclass
from typing import Any, Callable

from open_skydive.keys import redact_text


def _now_ms() -> int:
    return int(time.time() * 1000)


@dataclass(frozen=True, slots=True)
class LedgerEntry:
    """One metadata-only recorded action entry."""

    step_id: int
    tool: str
    summary: str
    timestamp_ms: int
    window_title: str = ""
    hwnd: int | None = None
    undo_kind: str = "none"  # "none" | "hotkey_undo" | "restore_clipboard" | "close_window"
    undo_payload: dict[str, Any] | None = None
    undone: bool = False


@dataclass(frozen=True, slots=True)
class UndoActionResult:
    step_id: int
    tool: str
    undo_kind: str
    dry_run: bool
    executed: bool
    detail: str


class ActionLedger:
    """Bounded journal supporting deterministic undo of the last N actions."""

    def __init__(self, *, maxlen: int = 256) -> None:
        self._entries: deque[LedgerEntry] = deque(maxlen=maxlen)
        self._next_id = 1

    def record(
        self,
        tool: str,
        summary: str,
        *,
        window_title: str = "",
        hwnd: int | None = None,
        undo_kind: str = "none",
        undo_payload: dict[str, Any] | None = None,
        timestamp_ms: int | None = None,
    ) -> LedgerEntry:
        """Append a redacted metadata entry with an optional rollback plan."""
        safe_payload: dict[str, Any] | None = None
        if undo_payload is not None:
            safe_payload = {}
            for k, v in undo_payload.items():
                if isinstance(v, str):
                    # Preserve non-secret clipboard snapshot for restore_clipboard,
                    # but never retain strings that match secret key patterns.
                    redacted = redact_text(v)
                    if k == "previous_text" and redacted != v:
                        # Refuse to persist secret-shaped text in undo history.
                        continue
                    safe_payload[k] = redacted
                else:
                    safe_payload[k] = v

        # If clipboard restore text was scrubbed as secret, downgrade undo_kind.
        effective_undo = undo_kind
        if undo_kind == "restore_clipboard" and (safe_payload is None or "previous_text" not in safe_payload):
            effective_undo = "none"

        entry = LedgerEntry(
            step_id=self._next_id,
            tool=tool,
            summary=redact_text(summary)[:200],
            timestamp_ms=_now_ms() if timestamp_ms is None else timestamp_ms,
            window_title=redact_text(window_title)[:160],
            hwnd=hwnd,
            undo_kind=effective_undo,
            undo_payload=safe_payload,
            undone=False,
        )
        self._next_id += 1
        self._entries.append(entry)
        return entry

    def recent(self, limit: int = 20) -> list[LedgerEntry]:
        return list(reversed(list(self._entries)))[: max(0, limit)]

    def clear(self) -> None:
        self._entries.clear()

    def _mark_undone(self, step_id: int) -> None:
        items = list(self._entries)
        for i, e in enumerate(items):
            if e.step_id == step_id:
                items[i] = LedgerEntry(
                    step_id=e.step_id,
                    tool=e.tool,
                    summary=e.summary,
                    timestamp_ms=e.timestamp_ms,
                    window_title=e.window_title,
                    hwnd=e.hwnd,
                    undo_kind=e.undo_kind,
                    undo_payload=e.undo_payload,
                    undone=True,
                )
                break
        self._entries.clear()
        self._entries.extend(items)

    def undo_last(
        self,
        count: int = 1,
        *,
        dry_run: bool = True,
        core: Any = None,
        executor: Callable[[LedgerEntry, bool], UndoActionResult] | None = None,
    ) -> list[UndoActionResult]:
        """Compute (and optionally execute) rollback actions for the last `count` entries."""
        if count <= 0:
            return []
        candidates = [e for e in reversed(list(self._entries)) if not e.undone][:count]
        results: list[UndoActionResult] = []
        for entry in candidates:
            if executor is not None:
                res = executor(entry, dry_run)
            else:
                res = self._default_undo(entry, dry_run=dry_run, core=core)
            results.append(res)
            if not dry_run and res.executed:
                self._mark_undone(entry.step_id)
        return results

    def _default_undo(self, entry: LedgerEntry, *, dry_run: bool, core: Any) -> UndoActionResult:
        if entry.undo_kind == "none":
            return UndoActionResult(entry.step_id, entry.tool, "none", dry_run, False, "No automatic undo available")

        if entry.undo_kind == "hotkey_undo":
            if dry_run:
                return UndoActionResult(entry.step_id, entry.tool, "hotkey_undo", True, False, "Would send Ctrl+Z")
            if core is None:
                return UndoActionResult(entry.step_id, entry.tool, "hotkey_undo", False, False, "No native core attached")
            if entry.hwnd is not None:
                try:
                    core.focus_window(entry.hwnd)
                except Exception:
                    pass
            res = core.press_hotkey(["ctrl", "z"], dry_run=False, aborted=False)
            ok = bool(getattr(res, "executed", False))
            return UndoActionResult(entry.step_id, entry.tool, "hotkey_undo", False, ok, "Sent Ctrl+Z" if ok else "Failed Ctrl+Z")

        if entry.undo_kind == "restore_clipboard":
            prev = (entry.undo_payload or {}).get("previous_text", "")
            if dry_run:
                return UndoActionResult(
                    entry.step_id,
                    entry.tool,
                    "restore_clipboard",
                    True,
                    False,
                    f"Would restore clipboard ({len(prev)} chars)",
                )
            if core is None:
                return UndoActionResult(entry.step_id, entry.tool, "restore_clipboard", False, False, "No native core attached")
            ok = bool(core.clipboard_set_text(str(prev)))
            return UndoActionResult(
                entry.step_id,
                entry.tool,
                "restore_clipboard",
                False,
                ok,
                "Restored clipboard" if ok else "Clipboard restore failed",
            )

        if entry.undo_kind == "close_window":
            target = (entry.undo_payload or {}).get("hwnd", entry.hwnd)
            if target is None:
                return UndoActionResult(entry.step_id, entry.tool, "close_window", dry_run, False, "No target hwnd")
            if dry_run:
                return UndoActionResult(entry.step_id, entry.tool, "close_window", True, False, f"Would close hwnd={target}")
            if core is None:
                return UndoActionResult(entry.step_id, entry.tool, "close_window", False, False, "No native core attached")
            ok = bool(core.manage_window(int(target), "close", 0, 0, 0, 0))
            return UndoActionResult(entry.step_id, entry.tool, "close_window", False, ok, f"Closed hwnd={target}" if ok else "Close failed")

        return UndoActionResult(entry.step_id, entry.tool, entry.undo_kind, dry_run, False, f"Unknown undo kind: {entry.undo_kind}")
