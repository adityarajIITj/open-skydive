"""Capability-scoped permissions and AST safety inspection for skills & SDK scripts."""

from __future__ import annotations

import ast
from dataclasses import dataclass, field

ALL_CAPABILITIES = frozenset(
    {
        "ui_read",
        "mouse",
        "keyboard",
        "motion_vm",
        "window",
        "clipboard",
        "app_launch",
        "net",
        "fs_read",
        "fs_write",
        "shell",
        "python_sdk",
    }
)

# Tool -> minimum capability set required before dispatch.
TOOL_CAPABILITIES: dict[str, frozenset[str]] = {
    "inspect_window_diff": frozenset({"ui_read"}),
    "list_windows": frozenset({"ui_read"}),
    "focus_window": frozenset({"window"}),
    "manage_window": frozenset({"window"}),
    "clipboard_get": frozenset({"clipboard"}),
    "clipboard_set": frozenset({"clipboard"}),
    "click": frozenset({"mouse"}),
    "click_anchor": frozenset({"mouse"}),
    "scroll": frozenset({"mouse"}),
    "drag_path": frozenset({"mouse", "motion_vm"}),
    "draw_shape": frozenset({"mouse", "motion_vm"}),
    "draw_paths": frozenset({"mouse", "motion_vm"}),
    "motion_program": frozenset({"mouse", "keyboard", "motion_vm"}),
    "type_text": frozenset({"keyboard"}),
    "press_hotkey": frozenset({"keyboard"}),
    "open_app": frozenset({"app_launch"}),
    "web_search": frozenset({"net"}),
    "fetch_doc": frozenset({"net"}),
    "run_shell": frozenset({"shell"}),
    "run_sdk_script": frozenset({"python_sdk"}),
}

_FORBIDDEN_IMPORTS = frozenset({"ctypes", "subprocess", "socket", "os", "sys", "pathlib", "shutil", "urllib", "http"})
_FORBIDDEN_CALLS = frozenset({"eval", "exec", "compile", "__import__", "open", "input"})

_SDK_METHOD_CAPS: dict[str, str] = {
    "windows": "ui_read",
    "uia_diff": "ui_read",
    "focus": "window",
    "manage_window": "window",
    "clipboard_get": "clipboard",
    "clipboard_set": "clipboard",
    "click": "mouse",
    "move": "mouse",
    "scroll": "mouse",
    "bezier": "motion_vm",
    "arc": "motion_vm",
    "polyline": "motion_vm",
    "type": "keyboard",
    "hotkey": "keyboard",
}


class CapabilityDeniedError(PermissionError):
    """Raised when a tool, skill, or SDK script requests an unapproved capability."""


@dataclass(slots=True)
class CapabilityGrant:
    """Explicit set of capabilities approved for a session, skill, or SDK script."""

    allowed: set[str] = field(default_factory=lambda: {"ui_read", "net"})

    def missing(self, required: set[str] | frozenset[str]) -> list[str]:
        return sorted(c for c in required if c not in self.allowed)

    def require(self, required: set[str] | frozenset[str], *, context: str = "") -> None:
        missing = self.missing(required)
        if missing:
            label = f" ({context})" if context else ""
            raise CapabilityDeniedError(
                f"Denied missing capabilities{label}: {', '.join(missing)}"
            )

    def grant(self, caps: set[str] | frozenset[str]) -> None:
        unknown = [c for c in caps if c not in ALL_CAPABILITIES]
        if unknown:
            raise ValueError(f"Unknown capabilities: {', '.join(sorted(unknown))}")
        self.allowed.update(caps)


def required_capabilities_for_tool(tool_name: str) -> frozenset[str]:
    return TOOL_CAPABILITIES.get(tool_name, frozenset())


@dataclass(frozen=True, slots=True)
class ScriptInspection:
    safe: bool
    capabilities: frozenset[str]
    violations: tuple[str, ...]


def inspect_python_capabilities(code: str) -> ScriptInspection:
    """Statically parse an SDK script to infer required capabilities and reject escapes."""
    try:
        tree = ast.parse(code)
    except SyntaxError as exc:
        return ScriptInspection(safe=False, capabilities=frozenset(), violations=(f"syntax_error: {exc}",))

    caps: set[str] = {"python_sdk"}
    violations: list[str] = []

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                root = alias.name.split(".")[0]
                if root in _FORBIDDEN_IMPORTS:
                    violations.append(f"forbidden_import: {root}")
                elif root != "math":
                    violations.append(f"disallowed_import: {root}")
        elif isinstance(node, ast.ImportFrom):
            root = (node.module or "").split(".")[0]
            if root in _FORBIDDEN_IMPORTS or root != "math":
                violations.append(f"disallowed_import: {root}")
        elif isinstance(node, ast.Attribute):
            if node.attr.startswith("__"):
                violations.append(f"forbidden_dunder: {node.attr}")
            if isinstance(node.value, ast.Name) and node.value.id == "skydive":
                cap = _SDK_METHOD_CAPS.get(node.attr)
                if cap:
                    caps.add(cap)
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
            if node.func.id in _FORBIDDEN_CALLS:
                violations.append(f"forbidden_call: {node.func.id}")

    return ScriptInspection(
        safe=not violations,
        capabilities=frozenset(caps),
        violations=tuple(sorted(set(violations))),
    )
