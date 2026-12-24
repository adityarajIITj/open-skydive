"""Sandboxed `skydive` Code-as-Action SDK & runner.

Allows a smart cloud planner to write ONE concise Python snippet using loops,
math, Bezier/Arc curves, UIA diffs, and verification instead of 40 round-trips.
Executes Motion VM operations atomically inside Rust (with kill-switch & yield).
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any

from open_skydive.capabilities import CapabilityGrant, inspect_python_capabilities

def _safe_import(
    name: str,
    _globals: Any = None,
    _locals: Any = None,
    _fromlist: Any = (),
    level: int = 0,
) -> Any:
    if level == 0 and name == "math":
        return math
    raise ImportError(f"Import of {name!r} is disallowed in skydive SDK")


_SAFE_BUILTINS: dict[str, Any] = {
    "__import__": _safe_import,
    "abs": abs,
    "all": all,
    "any": any,
    "bool": bool,
    "dict": dict,
    "enumerate": enumerate,
    "float": float,
    "int": int,
    "len": len,
    "list": list,
    "max": max,
    "min": min,
    "range": range,
    "round": round,
    "set": set,
    "sorted": sorted,
    "str": str,
    "sum": sum,
    "tuple": tuple,
    "zip": zip,
}


class SkydiveSdk:
    """Clean desktop action facade exposed to sandboxed Code-as-Action scripts."""

    def __init__(self, core: Any = None, *, dry_run: bool = True) -> None:
        self._core = core
        self.dry_run = dry_run
        self._ops: list[dict[str, Any]] = []
        self._uia_engine: Any = core.UiaDiffEngine() if core is not None and hasattr(core, "UiaDiffEngine") else None
        self.last_motion_result: Any = None

    def screen_size(self) -> tuple[int, int]:
        if self._core is None:
            return (1920, 1080)
        return tuple(self._core.screen_size())

    def windows(self) -> list[Any]:
        return list(self._core.list_windows()) if self._core is not None else []

    def focus(self, hwnd: int) -> bool:
        return bool(self._core.focus_window(hwnd)) if (self._core is not None and not self.dry_run) else True

    def manage_window(self, hwnd: int, action: str, x: int = 0, y: int = 0, w: int = 0, h: int = 0) -> bool:
        if self._core is None or self.dry_run:
            return True
        return bool(self._core.manage_window(hwnd, action, x, y, w, h))

    def uia_diff(self, hwnd: int | None = None, max_nodes: int = 160) -> Any:
        if self._uia_engine is None:
            return None
        return self._uia_engine.capture_and_diff(hwnd, max_nodes)

    def clipboard_get(self) -> str:
        return str(self._core.clipboard_get_text()) if self._core is not None else ""

    def clipboard_set(self, text: str) -> bool:
        if self._core is None or self.dry_run:
            return True
        return bool(self._core.clipboard_set_text(text))

    def move(self, x: int, y: int, duration_ms: int = 120) -> None:
        self._ops.append({"op": "move_to", "x": int(x), "y": int(y), "duration_ms": int(duration_ms)})

    def click(self, x: int, y: int, button: str = "left", clicks: int = 1, mods: list[str] | tuple[str, ...] = ()) -> None:
        self._ops.append(
            {"op": "click", "x": int(x), "y": int(y), "button": button, "clicks": int(clicks), "mods": list(mods)}
        )

    def scroll(self, x: int, y: int, dy: int = -120, dx: int = 0) -> None:
        self._ops.append({"op": "scroll", "x": int(x), "y": int(y), "delta_x": int(dx), "delta_y": int(dy)})

    def bezier(
        self,
        p0: tuple[float, float],
        p1: tuple[float, float],
        p2: tuple[float, float],
        p3: tuple[float, float],
        *,
        steps: int = 24,
        button: str = "left",
        step_delay_ms: int = 4,
    ) -> None:
        self._ops.append(
            {
                "op": "bezier",
                "p0": (float(p0[0]), float(p0[1])),
                "p1": (float(p1[0]), float(p1[1])),
                "p2": (float(p2[0]), float(p2[1])),
                "p3": (float(p3[0]), float(p3[1])),
                "steps": int(steps),
                "button": button,
                "step_delay_ms": int(step_delay_ms),
            }
        )

    def arc(
        self,
        cx: float,
        cy: float,
        rx: float,
        ry: float | None = None,
        *,
        start_deg: float = 0.0,
        end_deg: float = 360.0,
        steps: int = 48,
        button: str = "left",
        step_delay_ms: int = 4,
    ) -> None:
        self._ops.append(
            {
                "op": "arc",
                "cx": float(cx),
                "cy": float(cy),
                "rx": float(rx),
                "ry": float(rx if ry is None else ry),
                "start_deg": float(start_deg),
                "end_deg": float(end_deg),
                "steps": int(steps),
                "button": button,
                "step_delay_ms": int(step_delay_ms),
            }
        )

    def polyline(
        self,
        points: list[tuple[int, int]] | list[list[float]],
        *,
        button: str = "left",
        step_delay_ms: int = 4,
    ) -> None:
        self._ops.append(
            {
                "op": "polyline",
                "points": [(int(round(p[0])), int(round(p[1]))) for p in points],
                "button": button,
                "step_delay_ms": int(step_delay_ms),
            }
        )

    def type(self, text: str) -> None:
        self._ops.append({"op": "type_burst", "text": str(text)})

    def hotkey(self, *keys: str) -> None:
        self._ops.append({"op": "hotkey", "keys": [str(k) for k in keys]})

    def sleep(self, ms: int) -> None:
        self._ops.append({"op": "sleep", "ms": int(ms)})

    @property
    def queued_ops(self) -> list[dict[str, Any]]:
        return list(self._ops)

    def flush(self, *, aborted: bool = False) -> Any:
        ops = self._ops
        self._ops = []
        if not ops or self._core is None:
            return {"status": "dry_run_validated" if self.dry_run else "empty", "ops_run": len(ops), "ops_total": len(ops)}
        res = self._core.run_motion_program(ops, dry_run=self.dry_run, aborted=aborted)
        self.last_motion_result = res
        return res


@dataclass(frozen=True, slots=True)
class SdkRunResult:
    ok: bool
    status: str
    ops_queued: int
    capabilities: frozenset[str]
    error: str | None = None
    motion_result: Any = None


def run_sdk_script(
    code: str,
    sdk: SkydiveSdk,
    *,
    grant: CapabilityGrant,
    aborted: bool = False,
) -> SdkRunResult:
    """AST-verify, capability-check, execute in restricted globals, and flush via Motion VM."""
    inspection = inspect_python_capabilities(code)
    if not inspection.safe:
        return SdkRunResult(
            ok=False,
            status="blocked_unsafe_script",
            ops_queued=0,
            capabilities=inspection.capabilities,
            error=", ".join(inspection.violations),
        )
    missing = grant.missing(inspection.capabilities)
    if missing:
        return SdkRunResult(
            ok=False,
            status="denied_capabilities",
            ops_queued=0,
            capabilities=inspection.capabilities,
            error=f"Missing capabilities: {', '.join(missing)}",
        )

    env: dict[str, Any] = {
        "__builtins__": _SAFE_BUILTINS,
        "skydive": sdk,
        "math": math,
    }
    try:
        compiled = compile(code, "<skydive-sdk>", "exec")
        exec(compiled, env, env)  # noqa: S102 — gated by AST allowlist + CapabilityGrant
    except Exception as exc:
        sdk._ops.clear()
        return SdkRunResult(
            ok=False,
            status="script_error",
            ops_queued=0,
            capabilities=inspection.capabilities,
            error=str(exc),
        )

    queued = len(sdk.queued_ops)
    motion_res = sdk.flush(aborted=aborted)
    return SdkRunResult(
        ok=True,
        status="dry_run_validated" if sdk.dry_run else "executed",
        ops_queued=queued,
        capabilities=inspection.capabilities,
        motion_result=motion_res,
    )

