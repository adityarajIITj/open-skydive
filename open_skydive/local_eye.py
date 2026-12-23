"""Lazy stateless local vision eye powered by in-process Qwen3-VL-2B INT4 (CUDA).

Used by hybrid planners (e.g. Groq 120B) ONLY when visual grounding or screen
inspection is requested — pure text/OS commands use 0 MB VRAM.
Follows Hard Condition #8: single forward pass, zero chat history or retries.
"""

from __future__ import annotations

import gc
import logging
import threading
from typing import Any

from open_skydive.local_vlm_model import Qwen3VlLocalEngine, is_vlm_installed
from open_skydive.providers.free_combo import _extract_json_object

logger = logging.getLogger(__name__)

_DESCRIBE_SYSTEM = (
    "You are a concise screen inspector. Describe only what is visibly on screen "
    "in 1-3 short factual sentences (active window, canvas bounds, buttons, errors, or drawings)."
)
_LOCATE_SYSTEM = (
    "You are a precise UI element localizer using normalized 0..1000 coordinates "
    "(0,0 top-left; 1000,1000 bottom-right). Respond ONLY with JSON:\n"
    '{"found": true, "x": <0..1000>, "y": <0..1000>}\n'
    'or {"found": false}'
)


class LocalVisionEye:
    """Lazy, stateless single-pass local vision helper (0 VRAM until first visual call)."""

    def __init__(self, *, engine: Any = None, model_path: str = "") -> None:
        self._engine = engine
        self._model_path = model_path.strip()
        self._lock = threading.Lock()

    def _ensure_engine(self) -> Any:
        if self._engine is not None:
            return self._engine
        with self._lock:
            if self._engine is not None:
                return self._engine
            if self._model_path:
                self._engine = Qwen3VlLocalEngine(model_path=self._model_path, auto_install=False)
            elif is_vlm_installed():
                self._engine = Qwen3VlLocalEngine(auto_install=False)
            else:
                raise FileNotFoundError(
                    "Local Qwen3-VL-2B model is not installed. Install it from the GUI Local Models card."
                )
            return self._engine

    def describe(self, image_bytes: bytes, question: str) -> str:
        """Answer a factual question about a single screenshot."""
        eng = self._ensure_engine()
        q = question.strip() or "What is currently shown on screen?"
        return eng.generate(_DESCRIBE_SYSTEM, q, image_bytes, max_new_tokens=160).strip()

    def locate(
        self,
        image_bytes: bytes,
        target: str,
        *,
        frame_w: int = 1280,
        frame_h: int = 720,
    ) -> tuple[int, int] | None:
        """Locate a UI element and return `(x, y)` in frame pixel coordinates, or None."""
        eng = self._ensure_engine()
        prompt = f"Locate the center of: {target.strip()}"
        raw = eng.generate(_LOCATE_SYSTEM, prompt, image_bytes, max_new_tokens=64)
        obj = _extract_json_object(raw)
        if obj is None or obj.get("found") is False:
            return None
        try:
            nx = max(0, min(1000, int(obj["x"])))
            ny = max(0, min(1000, int(obj["y"])))
        except (KeyError, TypeError, ValueError):
            return None
        return (int(round((nx / 1000.0) * frame_w)), int(round((ny / 1000.0) * frame_h)))

    def close(self) -> None:
        with self._lock:
            if self._engine is not None:
                self._engine = None
                gc.collect()
