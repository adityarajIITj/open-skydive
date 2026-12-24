"""Live Set-of-Marks Vision HUD frame builder (WDA_EXCLUDEFROMCAPTURE compliant).

Produces compact numbered UIA bounding boxes and planned Motion VM trajectory
overlays that the Tauri Vision HUD / Studio Viewport renders at 60+ FPS, and
a compact prompt formatter (`[#1] button "Save"`) for vision models.
"""

from __future__ import annotations

import math
from dataclasses import asdict, dataclass
from typing import Any, Mapping


def _attr(obj: Any, key: str, default: Any = None) -> Any:
    if isinstance(obj, Mapping):
        return obj.get(key, default)
    return getattr(obj, key, default)


@dataclass(frozen=True, slots=True)
class SetOfMarksBox:
    mark_id: int
    control_type: str
    name: str
    left: int
    top: int
    right: int
    bottom: int
    center_x: int
    center_y: int
    is_enabled: bool = True


@dataclass(frozen=True, slots=True)
class TrajectoryOverlay:
    kind: str  # "click" | "polyline" | "bezier" | "arc"
    points: list[tuple[int, int]]
    label: str = ""


@dataclass(frozen=True, slots=True)
class HudOverlayFrame:
    window_title: str
    screen_w: int
    screen_h: int
    exclude_from_capture: bool
    dry_run: bool
    marks: list[SetOfMarksBox]
    trajectories: list[TrajectoryOverlay]

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _sample_bezier(
    p0: tuple[float, float],
    p1: tuple[float, float],
    p2: tuple[float, float],
    p3: tuple[float, float],
    steps: int = 20,
) -> list[tuple[int, int]]:
    pts: list[tuple[int, int]] = []
    n = max(2, steps)
    for i in range(n + 1):
        t = i / n
        mt = 1.0 - t
        x = mt**3 * p0[0] + 3 * mt**2 * t * p1[0] + 3 * mt * t**2 * p2[0] + t**3 * p3[0]
        y = mt**3 * p0[1] + 3 * mt**2 * t * p1[1] + 3 * mt * t**2 * p2[1] + t**3 * p3[1]
        pts.append((int(round(x)), int(round(y))))
    return pts


def _sample_arc(
    cx: float,
    cy: float,
    rx: float,
    ry: float,
    start_deg: float = 0.0,
    end_deg: float = 360.0,
    steps: int = 32,
) -> list[tuple[int, int]]:
    pts: list[tuple[int, int]] = []
    n = max(4, steps)
    for i in range(n + 1):
        ang = math.radians(start_deg + (end_deg - start_deg) * (i / n))
        pts.append((int(round(cx + math.cos(ang) * rx)), int(round(cy + math.sin(ang) * ry))))
    return pts


def build_hud_frame(
    nodes: list[Any],
    *,
    motion_ops: list[Mapping[str, Any]] | None = None,
    window_title: str = "",
    screen_size: tuple[int, int] = (1920, 1080),
    dry_run: bool = True,
    max_marks: int = 80,
) -> HudOverlayFrame:
    """Build a capture-excluded Set-of-Marks + trajectory overlay frame."""
    sw, sh = screen_size
    marks: list[SetOfMarksBox] = []
    for node in nodes:
        if _attr(node, "is_offscreen", False):
            continue
        left = int(_attr(node, "left", 0))
        top = int(_attr(node, "top", 0))
        right = int(_attr(node, "right", 0))
        bottom = int(_attr(node, "bottom", 0))
        if right <= left or bottom <= top:
            continue
        if right < 0 or bottom < 0 or left >= sw or top >= sh:
            continue
        marks.append(
            SetOfMarksBox(
                mark_id=len(marks) + 1,
                control_type=str(_attr(node, "control_type", "")),
                name=str(_attr(node, "name", "")),
                left=max(0, left),
                top=max(0, top),
                right=min(sw, right),
                bottom=min(sh, bottom),
                center_x=int(round((left + right) * 0.5)),
                center_y=int(round((top + bottom) * 0.5)),
                is_enabled=bool(_attr(node, "is_enabled", True)),
            )
        )
        if len(marks) >= max_marks:
            break

    trajectories: list[TrajectoryOverlay] = []
    for op in motion_ops or ():
        kind = str(op.get("op", ""))
        if kind == "click":
            trajectories.append(TrajectoryOverlay("click", [(int(op["x"]), int(op["y"]))], str(op.get("button", "left"))))
        elif kind == "polyline":
            pts = [(int(round(p[0])), int(round(p[1]))) for p in op.get("points", ())]
            if pts:
                trajectories.append(TrajectoryOverlay("polyline", pts))
        elif kind == "bezier":
            pts = _sample_bezier(
                tuple(op["p0"]),
                tuple(op["p1"]),
                tuple(op["p2"]),
                tuple(op["p3"]),
                steps=int(op.get("steps", 20)),
            )
            trajectories.append(TrajectoryOverlay("bezier", pts))
        elif kind == "arc":
            rx = float(op["rx"])
            ry = float(op.get("ry", rx))
            pts = _sample_arc(
                float(op["cx"]),
                float(op["cy"]),
                rx,
                ry,
                float(op.get("start_deg", 0.0)),
                float(op.get("end_deg", 360.0)),
                steps=int(op.get("steps", 32)),
            )
            trajectories.append(TrajectoryOverlay("arc", pts))

    return HudOverlayFrame(
        window_title=window_title,
        screen_w=sw,
        screen_h=sh,
        exclude_from_capture=True,  # Hard Condition #2 enforced on all HUD frames.
        dry_run=dry_run,
        marks=marks,
        trajectories=trajectories,
    )


def format_som_prompt(marks: list[SetOfMarksBox], *, limit: int = 40) -> str:
    """Emit compact Set-of-Marks lines suitable for cloud vision/planning prompts."""
    lines: list[str] = []
    for m in marks[:limit]:
        state = "" if m.is_enabled else " [disabled]"
        label = f' "{m.name}"' if m.name else ""
        lines.append(f"[#{m.mark_id}] {m.control_type}{label} ({m.center_x},{m.center_y}){state}")
    return "\n".join(lines)
