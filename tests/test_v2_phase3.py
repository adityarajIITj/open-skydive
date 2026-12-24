"""Phase 3 tests: Capabilities, Pre-Flight Simulator, Web Research, SDK, Router, Native Tools."""

from __future__ import annotations

import pytest

from open_skydive.capabilities import CapabilityGrant, inspect_python_capabilities
from open_skydive.native_tools import (
    TOOL_SPECS,
    to_anthropic_tools,
    to_gemini_declarations,
    to_openai_tools,
)
from open_skydive.router import choose_route
from open_skydive.sdk import SkydiveSdk, run_sdk_script
from open_skydive.simulator import simulate_plan
from open_skydive.web_research import fetch_doc_text, is_safe_public_url, web_search

core = pytest.importorskip("open_skydive_core")


def test_capability_ast_inspector_allows_math_and_blocks_escapes() -> None:
    good = inspect_python_capabilities(
        "import math\nskydive.arc(500, 400, math.cos(0) * 80)\nskydive.hotkey('ctrl', 's')\n"
    )
    assert good.safe is True
    assert {"python_sdk", "motion_vm", "keyboard"}.issubset(good.capabilities)

    bad = inspect_python_capabilities("import os\neval('1+1')\nx = ().__class__\n")
    assert bad.safe is False
    assert any("os" in v for v in bad.violations)
    assert any("eval" in v for v in bad.violations)
    assert any("__class__" in v for v in bad.violations)


def test_preflight_simulator_catches_bounds_handles_and_caps() -> None:
    grant = CapabilityGrant({"ui_read", "mouse"})
    report = simulate_plan(
        [
            {"tool": "click", "x": 100, "y": 200},
            {"tool": "click", "x": 9999, "y": 10},
            {"tool": "focus_window", "hwnd": 999},
            {"tool": "run_sdk_script", "code": "import subprocess"},
        ],
        screen_size=(1920, 1080),
        window_hwnds={101, 202},
        grant=grant,
    )
    assert report.ok is False
    assert report.checked_steps == 4
    assert any("outside screen" in i for i in report.issues)
    assert any("missing capabilities" in i for i in report.issues)
    assert any("not found" in i for i in report.issues)
    assert any("unsafe script" in i for i in report.issues)


def test_sdk_3d_house_script_executes_in_rust_motion_vm_dry_run() -> None:
    code = """
import math
w, h = skydive.screen_size()
cx, cy = w * 0.5, h * 0.55
# Front face + side perspective + pitched roof + door
skydive.polyline([(cx - 120, cy - 80), (cx + 40, cy - 80), (cx + 40, cy + 80), (cx - 120, cy + 80), (cx - 120, cy - 80)])
skydive.polyline([(cx + 40, cy - 80), (cx + 130, cy - 120), (cx + 130, cy + 40), (cx + 40, cy + 80)])
skydive.polyline([(cx - 120, cy - 80), (cx - 40, cy - 160), (cx + 40, cy - 80)])
skydive.bezier((cx - 55, cy + 80), (cx - 55, cy + 10), (cx - 15, cy + 10), (cx - 15, cy + 80), steps=16)
skydive.arc(cx + 85, cy - 25, 16)
"""
    sdk = SkydiveSdk(core, dry_run=True)
    denied = run_sdk_script(code, sdk, grant=CapabilityGrant({"ui_read"}))
    assert denied.ok is False and denied.status == "denied_capabilities"

    res = run_sdk_script(code, sdk, grant=CapabilityGrant({"python_sdk", "motion_vm"}))
    assert res.ok is True
    assert res.status == "dry_run_validated"
    assert res.ops_queued == 5
    assert res.motion_result.ops_run == 5
    assert res.motion_result.status == "dry_run_validated"


def test_web_research_parser_and_ssrf_guards() -> None:
    assert is_safe_public_url("file:///C:/Windows/win.ini") is False
    assert is_safe_public_url("http://localhost:8000") is False
    assert is_safe_public_url("http://127.0.0.1/secret") is False
    assert is_safe_public_url("http://192.168.1.1/admin") is False
    assert is_safe_public_url("https://docs.blender.org/manual/en/latest/") is True

    fake_ddg = """
    <a class="result__a" href="//duckduckgo.com/l/?uddg=https%3A%2F%2Fexample.com%2Fdocs">Blender <b>Shortcuts</b></a>
    <a class="result__snippet">Press G to grab, R to rotate, S to scale.</a>
    """
    hits = web_search("blender shortcuts", fetch=lambda _u, _t: fake_ddg)
    assert len(hits) == 1
    assert hits[0].url == "https://example.com/docs"
    assert hits[0].title == "Blender Shortcuts"
    assert "grab" in hits[0].snippet

    text = fetch_doc_text(
        "https://example.com/docs",
        fetch=lambda _u, _t: "<html><style>.x{}</style><script>bad()</script><body><p>Press Ctrl+S</p></body></html>",
    )
    assert text == "Press Ctrl+S"


def test_smart_router_and_native_tool_exporters() -> None:
    r_fast = choose_route(available_keys={"groq": True, "openai": True})
    assert r_fast.provider == "groq" and r_fast.role == "fast"

    r_vis = choose_route(available_keys={"groq": True, "openai": True}, needs_vision=True)
    assert r_vis.provider == "openai" and r_vis.role == "vision"

    r_esc = choose_route(available_keys={"groq": True, "anthropic": True}, stalled_attempts=2)
    assert r_esc.provider == "anthropic" and r_esc.role == "escalation"

    r_off = choose_route(available_keys={"groq": True}, prefer_offline=True)
    assert r_off.provider == "local_vlm" and r_off.role == "offline"

    assert len(TOOL_SPECS) == 15
    assert len(to_openai_tools()) == 15
    assert len(to_anthropic_tools()) == 15
    assert len(to_gemini_declarations()) == 15
    assert all(t["type"] == "function" for t in to_openai_tools())
    assert all("input_schema" in t for t in to_anthropic_tools())
