"""Event-Driven Automations Daemon binding OS events to zero-token compiled skills.

Listens to `open_skydive_core.OsEventWatcher` (SetWinEventHook push stream),
matches `AutomationRule` triggers with cooldown deduplication, enforces kill-switch
and Human-First Yield gates, and dispatches compiled skills locally at 0 tokens.
"""

from __future__ import annotations

import time
from collections import deque
from dataclasses import dataclass, field
from typing import Any, Callable

from open_skydive.capabilities import CapabilityGrant
from open_skydive.skills import CompiledSkill, SkillReplayResult, replay_skill


def _now_ms() -> int:
    return int(time.time() * 1000)


def _ev_attr(event: Any, key: str, default: Any = "") -> Any:
    if isinstance(event, dict):
        return event.get(key, default)
    return getattr(event, key, default)


@dataclass(slots=True)
class AutomationRule:
    """Binds a SetWinEventHook event filter to a compiled zero-token skill."""

    rule_id: str
    skill_id: str
    event_kind: str = "*"  # e.g. "window_opened", "focus_changed", "dialog_popped", "*"
    title_contains: str = ""
    class_name: str = ""
    cooldown_ms: int = 3000
    enabled: bool = True
    dry_run: bool = True
    grant: CapabilityGrant = field(default_factory=lambda: CapabilityGrant({"ui_read"}))

    def matches(self, event: Any) -> bool:
        if not self.enabled:
            return False
        kind = str(_ev_attr(event, "kind", ""))
        if self.event_kind != "*" and kind != self.event_kind:
            return False
        if self.title_contains:
            title = str(_ev_attr(event, "title", ""))
            if self.title_contains.lower() not in title.lower():
                return False
        if self.class_name:
            cname = str(_ev_attr(event, "class_name", ""))
            if self.class_name.lower() != cname.lower():
                return False
        return True


@dataclass(frozen=True, slots=True)
class AutomationRunRecord:
    """Metadata-only execution record emitted when a rule fires."""

    rule_id: str
    skill_id: str
    event_kind: str
    event_title: str
    timestamp_ms: int
    result: SkillReplayResult


class AutomationsDaemon:
    """Polls OS events (or injected test events) and fires matching compiled skills."""

    def __init__(
        self,
        *,
        watcher: Any = None,
        skills: dict[str, CompiledSkill] | None = None,
        uia_snapshot_fn: Callable[[], tuple[list[Any], tuple[int, int, int, int]]] | None = None,
        dispatch_fn: Callable[[str, dict[str, Any], bool], Any] | None = None,
        aborted_fn: Callable[[], bool] | None = None,
        history_maxlen: int = 64,
    ) -> None:
        self._watcher = watcher
        self._skills: dict[str, CompiledSkill] = dict(skills or {})
        self._rules: dict[str, AutomationRule] = {}
        self._last_fired_ms: dict[str, int] = {}
        self._uia_snapshot_fn = uia_snapshot_fn
        self._dispatch_fn = dispatch_fn
        self._aborted_fn = aborted_fn
        self._history: deque[AutomationRunRecord] = deque(maxlen=history_maxlen)

    def register_skill(self, skill: CompiledSkill) -> None:
        self._skills[skill.skill_id] = skill

    def add_rule(self, rule: AutomationRule) -> None:
        self._rules[rule.rule_id] = rule

    def remove_rule(self, rule_id: str) -> bool:
        return self._rules.pop(rule_id, None) is not None

    @property
    def rules(self) -> list[AutomationRule]:
        return list(self._rules.values())

    @property
    def history(self) -> list[AutomationRunRecord]:
        return list(reversed(list(self._history)))

    def process_events(
        self,
        events: list[Any],
        *,
        now_ms: int | None = None,
    ) -> list[AutomationRunRecord]:
        """Evaluate rules against a batch of OS events with cooldown + abort checks."""
        ts = _now_ms() if now_ms is None else now_ms
        emitted: list[AutomationRunRecord] = []
        if self._aborted_fn is not None and self._aborted_fn():
            return emitted

        for ev in events:
            for rule in self._rules.values():
                if not rule.matches(ev):
                    continue
                last = self._last_fired_ms.get(rule.rule_id)
                if last is not None and (ts - last) < rule.cooldown_ms:
                    continue
                skill = self._skills.get(rule.skill_id)
                if skill is None:
                    continue
                if self._aborted_fn is not None and self._aborted_fn():
                    return emitted

                result = replay_skill(
                    skill,
                    grant=rule.grant,
                    dry_run=rule.dry_run,
                    uia_snapshot_fn=self._uia_snapshot_fn,
                    dispatch_fn=self._dispatch_fn,
                    aborted_fn=self._aborted_fn,
                )
                self._last_fired_ms[rule.rule_id] = ts
                rec = AutomationRunRecord(
                    rule_id=rule.rule_id,
                    skill_id=rule.skill_id,
                    event_kind=str(_ev_attr(ev, "kind", "")),
                    event_title=str(_ev_attr(ev, "title", "")),
                    timestamp_ms=ts,
                    result=result,
                )
                self._history.append(rec)
                emitted.append(rec)
        return emitted

    def poll_once(self, *, max_count: int = 32, now_ms: int | None = None) -> list[AutomationRunRecord]:
        """Drain pending events from the attached Rust `OsEventWatcher` and fire rules."""
        if self._watcher is None:
            return []
        events = list(self._watcher.poll(max_count))
        if not events:
            return []
        return self.process_events(events, now_ms=now_ms)
