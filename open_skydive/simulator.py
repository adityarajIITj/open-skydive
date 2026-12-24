"""Pre-flight dry-run simulator validating plans against live OS state before sending input."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable

from open_skydive.capabilities import (
    CapabilityGrant,
    inspect_python_capabilities,
    required_capabilities_for_tool,
)


@dataclass(frozen=True, slots=True)
class SimulationReport:
    ok: bool
    checked_steps: int
    issues: tuple[str, ...]
    warnings: tuple[str, ...]


def simulate_plan(
    steps: list[dict[str, Any]],
    *,
    screen_size: tuple[int, int] = (1920, 1080),
    window_hwnds: set[int] | None = None,
    grant: CapabilityGrant | None = None,
    app_resolver: Callable[[str], str | None] | None = None,
) -> SimulationReport:
    """Validate a tool-call plan against screen bounds, handles, permissions, and AST safety."""
    w, h = screen_size
    issues: list[str] = []
    warnings: list[str] = []

    for i, step in enumerate(steps):
        name = str(step.get("tool") or step.get("name") or "").strip()
        args = step.get("args") if isinstance(step.get("args"), dict) else step
        if not name:
            issues.append(f"step[{i}]: missing tool name")
            continue

        if grant is not None:
            missing = grant.missing(required_capabilities_for_tool(name))
            if missing:
                issues.append(f"step[{i}] ({name}): missing capabilities {', '.join(missing)}")

        if name in ("click", "click_anchor", "scroll"):
            x, y = args.get("x"), args.get("y")
            if x is None or y is None:
                issues.append(f"step[{i}] ({name}): missing x/y coordinates")
            else:
                xi, yi = int(x), int(y)
                if not (0 <= xi < w and 0 <= yi < h):
                    issues.append(f"step[{i}] ({name}): ({xi}, {yi}) outside screen {w}x{h}")

        elif name in ("focus_window", "manage_window"):
            hwnd = args.get("hwnd")
            if hwnd is None:
                issues.append(f"step[{i}] ({name}): missing hwnd")
            elif window_hwnds is not None and int(hwnd) not in window_hwnds:
                issues.append(f"step[{i}] ({name}): hwnd {hwnd} not found in active windows")

        elif name == "open_app" and app_resolver is not None:
            app = str(args.get("app", "")).strip()
            if not app:
                issues.append(f"step[{i}] (open_app): empty app name")
            elif app_resolver(app) is None:
                warnings.append(f"step[{i}] (open_app): {app!r} not pre-resolved (will try ShellExecute)")

        elif name == "run_sdk_script":
            code = str(args.get("code", ""))
            insp = inspect_python_capabilities(code)
            if not insp.safe:
                issues.append(f"step[{i}] (run_sdk_script): unsafe script: {', '.join(insp.violations)}")
            elif grant is not None:
                missing = grant.missing(insp.capabilities)
                if missing:
                    issues.append(f"step[{i}] (run_sdk_script): missing capabilities {', '.join(missing)}")

        elif name == "motion_program":
            ops = args.get("ops")
            if not isinstance(ops, list) or not ops:
                issues.append(f"step[{i}] (motion_program): ops must be a non-empty list")

    return SimulationReport(
        ok=not issues,
        checked_steps=len(steps),
        issues=tuple(issues),
        warnings=tuple(warnings),
    )
