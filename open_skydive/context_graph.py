"""Cross-App Context Graph (metadata-only, zero secrets, zero raw frames).

Tracks recent windows, touched/saved files, active URLs, and redacted clipboard
previews so follow-up commands like "attach the file I just saved to the tab I
opened" resolve deterministically without re-sending bloated history.
"""

from __future__ import annotations

import hashlib
import time
from collections import deque
from dataclasses import dataclass, field
from typing import Any

from open_skydive.keys import redact_text


def _now_ms() -> int:
    return int(time.time() * 1000)


def _preview(text: str, limit: int = 120) -> str:
    cleaned = redact_text(text).replace("\r", " ").replace("\n", " ").strip()
    if len(cleaned) <= limit:
        return cleaned
    return cleaned[: limit - 1] + "…"


@dataclass(frozen=True, slots=True)
class ContextNode:
    """One metadata-only entry inside the rolling context graph."""

    node_id: int
    kind: str  # "window" | "file" | "clipboard" | "url" | "action"
    label: str
    value: str
    timestamp_ms: int
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class ContextEdge:
    """Directed relationship linking two context nodes (e.g. 'saved_in', 'copied_from')."""

    src_id: int
    dst_id: int
    relation: str
    timestamp_ms: int


class CrossAppContextGraph:
    """Bounded rolling graph of recent desktop entities for reference resolution."""

    def __init__(self, *, max_nodes: int = 64, max_edges: int = 128, ttl_seconds: float = 1800.0) -> None:
        self._nodes: deque[ContextNode] = deque(maxlen=max_nodes)
        self._edges: deque[ContextEdge] = deque(maxlen=max_edges)
        self._ttl_ms = int(ttl_seconds * 1000)
        self._next_id = 1
        self._last_window_id: int | None = None

    def _alloc_id(self) -> int:
        nid = self._next_id
        self._next_id += 1
        return nid

    def _prune(self, now_ms: int) -> None:
        cutoff = now_ms - self._ttl_ms
        while self._nodes and self._nodes[0].timestamp_ms < cutoff:
            self._nodes.popleft()
        live_ids = {n.node_id for n in self._nodes}
        kept_edges = [e for e in self._edges if e.timestamp_ms >= cutoff and e.src_id in live_ids and e.dst_id in live_ids]
        if len(kept_edges) != len(self._edges):
            self._edges.clear()
            self._edges.extend(kept_edges)
        if self._last_window_id is not None and self._last_window_id not in live_ids:
            self._last_window_id = None

    def _add_edge(self, src_id: int, dst_id: int, relation: str, ts_ms: int) -> None:
        self._edges.append(ContextEdge(src_id=src_id, dst_id=dst_id, relation=relation, timestamp_ms=ts_ms))

    def record_window(self, hwnd: int, title: str, *, app: str = "", timestamp_ms: int | None = None) -> ContextNode:
        ts = _now_ms() if timestamp_ms is None else timestamp_ms
        self._prune(ts)
        node = ContextNode(
            node_id=self._alloc_id(),
            kind="window",
            label=_preview(app or title, 48),
            value=_preview(title, 160),
            timestamp_ms=ts,
            metadata={"hwnd": int(hwnd), "app": _preview(app, 48)},
        )
        self._nodes.append(node)
        if self._last_window_id is not None:
            self._add_edge(self._last_window_id, node.node_id, "switched_to", ts)
        self._last_window_id = node.node_id
        return node

    def record_file(
        self,
        path: str,
        *,
        action: str = "saved",
        window_node_id: int | None = None,
        timestamp_ms: int | None = None,
    ) -> ContextNode:
        ts = _now_ms() if timestamp_ms is None else timestamp_ms
        self._prune(ts)
        safe_path = redact_text(str(path))
        leaf = safe_path.replace("\\", "/").rsplit("/", 1)[-1] or safe_path
        node = ContextNode(
            node_id=self._alloc_id(),
            kind="file",
            label=_preview(leaf, 64),
            value=safe_path,
            timestamp_ms=ts,
            metadata={"action": action},
        )
        self._nodes.append(node)
        anchor = window_node_id if window_node_id is not None else self._last_window_id
        if anchor is not None:
            self._add_edge(node.node_id, anchor, f"{action}_in", ts)
        return node

    def record_clipboard(
        self,
        text: str,
        *,
        window_node_id: int | None = None,
        timestamp_ms: int | None = None,
    ) -> ContextNode:
        """Store only a redacted short preview + SHA-256 prefix (never raw secrets)."""
        ts = _now_ms() if timestamp_ms is None else timestamp_ms
        self._prune(ts)
        raw_bytes = text.encode("utf-8", errors="ignore")
        digest = hashlib.sha256(raw_bytes).hexdigest()[:16]
        redacted = redact_text(text)
        was_redacted = redacted != text
        preview_val = "[REDACTED]" if was_redacted else _preview(redacted, 96)
        node = ContextNode(
            node_id=self._alloc_id(),
            kind="clipboard",
            label=f"clip:{digest[:8]}",
            value=preview_val,
            timestamp_ms=ts,
            metadata={"sha256_16": digest, "length": len(text), "redacted": was_redacted},
        )
        self._nodes.append(node)
        anchor = window_node_id if window_node_id is not None else self._last_window_id
        if anchor is not None:
            self._add_edge(node.node_id, anchor, "copied_from", ts)
        return node

    def record_url(
        self,
        url: str,
        *,
        title: str = "",
        window_node_id: int | None = None,
        timestamp_ms: int | None = None,
    ) -> ContextNode:
        ts = _now_ms() if timestamp_ms is None else timestamp_ms
        self._prune(ts)
        node = ContextNode(
            node_id=self._alloc_id(),
            kind="url",
            label=_preview(title or url, 64),
            value=_preview(url, 240),
            timestamp_ms=ts,
            metadata={},
        )
        self._nodes.append(node)
        anchor = window_node_id if window_node_id is not None else self._last_window_id
        if anchor is not None:
            self._add_edge(node.node_id, anchor, "opened_in", ts)
        return node

    def latest(self, kind: str, *, now_ms: int | None = None) -> ContextNode | None:
        self._prune(_now_ms() if now_ms is None else now_ms)
        for node in reversed(self._nodes):
            if node.kind == kind:
                return node
        return None

    def recent(self, *, kind: str | None = None, limit: int = 8, now_ms: int | None = None) -> list[ContextNode]:
        self._prune(_now_ms() if now_ms is None else now_ms)
        items = [n for n in reversed(self._nodes) if kind is None or n.kind == kind]
        return items[: max(0, limit)]

    def resolve_reference(self, phrase: str, *, now_ms: int | None = None) -> ContextNode | None:
        """Resolve short natural references like 'last file', 'tab I opened', 'clipboard'."""
        q = phrase.lower()
        if any(tok in q for tok in ("file", "document", "saved", "downloaded")):
            return self.latest("file", now_ms=now_ms)
        if any(tok in q for tok in ("tab", "url", "page", "site", "link")):
            return self.latest("url", now_ms=now_ms)
        if any(tok in q for tok in ("clip", "copied", "paste")):
            return self.latest("clipboard", now_ms=now_ms)
        if any(tok in q for tok in ("window", "app", "previous")):
            return self.latest("window", now_ms=now_ms)
        return None

    def summary_lines(self, *, limit: int = 6, now_ms: int | None = None) -> list[str]:
        """Compact prompt-ready metadata summary (strictly redacted)."""
        return [
            f"[{n.kind}] {n.label}: {n.value}"
            for n in self.recent(limit=limit, now_ms=now_ms)
        ]

    @property
    def edges(self) -> tuple[ContextEdge, ...]:
        return tuple(self._edges)

    def clear(self) -> None:
        self._nodes.clear()
        self._edges.clear()
        self._last_window_id = None
