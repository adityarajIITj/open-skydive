"""Canonical native function-calling tool schemas for OpenAI, Groq, Anthropic, and Gemini."""

from __future__ import annotations

from typing import Any

TOOL_SPECS: tuple[dict[str, Any], ...] = (
    {
        "name": "inspect_window_diff",
        "description": "Capture the active (or specified) window UIA tree delta (+/-/~/=) in <15 ms.",
        "parameters": {
            "type": "object",
            "properties": {
                "hwnd": {"type": "integer", "description": "Optional window handle (defaults to foreground)."},
                "max_nodes": {"type": "integer", "default": 160},
            },
        },
    },
    {
        "name": "list_windows",
        "description": "List visible top-level windows with hwnd, title, bounds, and foreground flag.",
        "parameters": {"type": "object", "properties": {}},
    },
    {
        "name": "focus_window",
        "description": "Bring a window handle to the foreground (restoring if minimized).",
        "parameters": {
            "type": "object",
            "properties": {"hwnd": {"type": "integer"}},
            "required": ["hwnd"],
        },
    },
    {
        "name": "manage_window",
        "description": "Minimize, maximize, restore, close, or move/resize a window by handle.",
        "parameters": {
            "type": "object",
            "properties": {
                "hwnd": {"type": "integer"},
                "action": {"type": "string", "enum": ["minimize", "maximize", "restore", "close", "move_resize"]},
                "x": {"type": "integer"},
                "y": {"type": "integer"},
                "w": {"type": "integer"},
                "h": {"type": "integer"},
            },
            "required": ["hwnd", "action"],
        },
    },
    {
        "name": "clipboard_get",
        "description": "Read plain text from the Windows clipboard.",
        "parameters": {"type": "object", "properties": {}},
    },
    {
        "name": "clipboard_set",
        "description": "Write plain text to the Windows clipboard.",
        "parameters": {
            "type": "object",
            "properties": {"text": {"type": "string"}},
            "required": ["text"],
        },
    },
    {
        "name": "click",
        "description": "Click at exact DPI-aware pixel coordinates with optional button, clicks, and modifiers.",
        "parameters": {
            "type": "object",
            "properties": {
                "x": {"type": "integer"},
                "y": {"type": "integer"},
                "button": {"type": "string", "enum": ["left", "right", "middle"], "default": "left"},
                "clicks": {"type": "integer", "default": 1},
                "mods": {"type": "array", "items": {"type": "string"}},
            },
            "required": ["x", "y"],
        },
    },
    {
        "name": "scroll",
        "description": "Scroll horizontally/vertically at exact screen coordinates.",
        "parameters": {
            "type": "object",
            "properties": {
                "x": {"type": "integer"},
                "y": {"type": "integer"},
                "delta_x": {"type": "integer", "default": 0},
                "delta_y": {"type": "integer", "default": -120},
            },
            "required": ["x", "y"],
        },
    },
    {
        "name": "motion_program",
        "description": "Execute a smooth batch of Motion VM ops (move_to, click, bezier, arc, polyline, type_burst, hotkey, sleep) in Rust.",
        "parameters": {
            "type": "object",
            "properties": {"ops": {"type": "array", "items": {"type": "object"}}},
            "required": ["ops"],
        },
    },
    {
        "name": "type_text",
        "description": "Type Unicode text with optional Enter key.",
        "parameters": {
            "type": "object",
            "properties": {
                "text": {"type": "string"},
                "press_enter": {"type": "boolean", "default": False},
            },
            "required": ["text"],
        },
    },
    {
        "name": "press_hotkey",
        "description": "Press and release a key chord (e.g. ['ctrl', 's'], ['alt', 'f4']).",
        "parameters": {
            "type": "object",
            "properties": {"keys": {"type": "array", "items": {"type": "string"}}},
            "required": ["keys"],
        },
    },
    {
        "name": "open_app",
        "description": "Launch any installed Win32, Store/UWP, Start Menu app, or URL dynamically.",
        "parameters": {
            "type": "object",
            "properties": {"app": {"type": "string"}},
            "required": ["app"],
        },
    },
    {
        "name": "web_search",
        "description": "Search the live web for docs, keyboard shortcuts, or workflows on unfamiliar apps.",
        "parameters": {
            "type": "object",
            "properties": {
                "query": {"type": "string"},
                "max_results": {"type": "integer", "default": 5},
            },
            "required": ["query"],
        },
    },
    {
        "name": "fetch_doc",
        "description": "Fetch clean stripped text from a public HTTP(S) documentation page.",
        "parameters": {
            "type": "object",
            "properties": {
                "url": {"type": "string"},
                "max_chars": {"type": "integer", "default": 4000},
            },
            "required": ["url"],
        },
    },
    {
        "name": "run_sdk_script",
        "description": "Run a sandboxed Python snippet using the `skydive` SDK and `math` module to drive complex Motion VM sequences in one turn.",
        "parameters": {
            "type": "object",
            "properties": {"code": {"type": "string"}},
            "required": ["code"],
        },
    },
)


def to_openai_tools() -> list[dict[str, Any]]:
    """Export tool specs for OpenAI, Groq, and OpenRouter Chat Completions API."""
    return [
        {
            "type": "function",
            "function": {
                "name": s["name"],
                "description": s["description"],
                "parameters": s["parameters"],
            },
        }
        for s in TOOL_SPECS
    ]


def to_anthropic_tools() -> list[dict[str, Any]]:
    """Export tool specs for Anthropic Messages API."""
    return [
        {
            "name": s["name"],
            "description": s["description"],
            "input_schema": s["parameters"],
        }
        for s in TOOL_SPECS
    ]


def to_gemini_declarations() -> list[dict[str, Any]]:
    """Export tool specs for Gemini functionDeclarations."""
    return [
        {
            "name": s["name"],
            "description": s["description"],
            "parameters": s["parameters"],
        }
        for s in TOOL_SPECS
    ]
