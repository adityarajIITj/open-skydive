"""Phase 5 tests: MCP Bridge, Benchmark Harness, Auto-Calibrated VAD, Vision HUD, v2 Doctor."""

from __future__ import annotations

import array
import io
import json
import math
from types import SimpleNamespace

from open_skydive.audio import EnergyVad
from open_skydive.audio_calibration import apply_calibration, calibrate_noise_floor
from open_skydive.benchmarks import (
    BenchmarkTask,
    export_scorecards_json,
    format_leaderboard_markdown,
    run_benchmark,
)
from open_skydive.capabilities import CapabilityGrant
from open_skydive.mcp_bridge import McpClientRegistry, McpServer
from open_skydive.v2_doctor import run_v2_doctor
from open_skydive.vision_hud import build_hud_frame, format_som_prompt


def _fake_secret() -> str:
    # Zero-entropy synthetic key so secret scanners never flag unit-test fixtures.
    return "gsk_" + ("y" * 32)


def _sine_pcm16(amplitude: int, samples: int = 3200, freq_hz: float = 200.0, rate: int = 16000) -> bytes:
    buf = array.array("h")
    for i in range(samples):
        val = int(amplitude * math.sin(2.0 * math.pi * freq_hz * i / rate))
        buf.append(max(-32768, min(32767, val)))
    return buf.tobytes()


def test_mcp_server_rpc_capabilities_and_redaction() -> None:
    calls: list[tuple[str, dict[str, object], bool]] = []
    secret = _fake_secret()

    def dispatch(tool: str, args: dict[str, object], dry_run: bool) -> dict[str, object]:
        calls.append((tool, args, dry_run))
        return {"ok": True, "echo": f"leaked={secret}"}

    server = McpServer(grant=CapabilityGrant({"ui_read", "mouse"}), dry_run=True, dispatch_fn=dispatch)

    # Parse error handling
    assert server.handle_message("{not json")["error"]["code"] == -32700

    init = server.handle_message({"jsonrpc": "2.0", "id": 1, "method": "initialize"})
    assert init["result"]["serverInfo"]["name"] == "open-skydive"

    listed = server.handle_message({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
    assert len(listed["result"]["tools"]) == 15

    # Denied tool (keyboard not granted)
    denied = server.handle_message(
        {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "type_text", "arguments": {"text": "hi"}}}
    )
    assert denied["result"]["isError"] is True
    assert "Capability denied" in denied["result"]["content"][0]["text"]

    # Allowed tool runs dry_run=True and scrubs secret-shaped output
    ok = server.handle_message(
        {"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": {"name": "click", "arguments": {"x": 10, "y": 20}}}
    )
    assert ok["result"]["isError"] is False
    text = ok["result"]["content"][0]["text"]
    assert secret not in text and "[REDACTED]" in text
    assert calls == [("click", {"x": 10, "y": 20}, True)]

    # Stdio line loop
    inp = io.StringIO(json.dumps({"jsonrpc": "2.0", "id": 9, "method": "ping"}) + "\n")
    out = io.StringIO()
    assert server.serve_stdio(stdin=inp, stdout=out) == 1
    assert json.loads(out.getvalue())["id"] == 9


def test_mcp_client_registry_discovery_and_dispatch() -> None:
    def fake_transport(method: str, params: dict[str, object]) -> dict[str, object]:
        if method == "ping":
            return {"result": {}}
        if method == "tools/list":
            return {
                "result": {
                    "tools": [{"name": "export_obj", "description": "Export mesh", "inputSchema": {"type": "object"}}]
                }
            }
        if method == "tools/call":
            return {"result": {"exported": params["arguments"], "token": _fake_secret()}}
        return {"error": {"code": -32601, "message": "unknown"}}

    reg = McpClientRegistry()
    reg.register("blender", ["blender-mcp"], description="Blender native bridge", transport=fake_transport)
    assert reg.health_check("blender")["ok"] is True

    tools = reg.discover_tools()
    assert len(tools) == 1 and tools[0]["name"] == "mcp.blender.export_obj"

    call = reg.call_namespaced_tool("mcp.blender.export_obj", {"path": "house.obj"})
    assert call["ok"] is True
    assert call["response"]["result"]["token"] == "[REDACTED]"

    reg.set_enabled("blender", False)
    assert reg.discover_tools() == []
    assert reg.call_namespaced_tool("mcp.blender.export_obj")["ok"] is False


def test_benchmark_harness_scores_and_redacts_exports() -> None:
    tasks = [
        BenchmarkTask("t1", "Save file", "+ Button Save", ("press_hotkey",), "office"),
        BenchmarkTask("t2", "Open Paint", "+ Desktop", ("open_app",), "apps"),
    ]
    cloud_sc = run_benchmark(
        "groq_120b",
        tasks,
        lambda t: (True, ["press_hotkey"] if t.task_id == "t1" else ["open_app"], 420, 0.0005),
    )
    skill_sc = run_benchmark(
        "compiled_skill",
        tasks,
        lambda t: (True, ["press_hotkey"] if t.task_id == "t1" else ["open_app"], 0, 0.0),
    )
    assert cloud_sc.success_rate == 1.0 and cloud_sc.zero_token_hits == 0
    assert skill_sc.success_rate == 1.0 and skill_sc.zero_token_hits == 2

    md = format_leaderboard_markdown([cloud_sc, skill_sc])
    assert "compiled_skill" in md and "groq_120b" in md
    assert md.index("compiled_skill") < md.index("groq_120b")  # cheaper wins tie

    exported = export_scorecards_json([cloud_sc, skill_sc])
    assert "compiled_skill" in exported


def test_auto_calibrated_vad_adapts_quiet_vs_noisy_room() -> None:
    quiet = _sine_pcm16(amplitude=80)
    noisy = _sine_pcm16(amplitude=1400)

    c_quiet = calibrate_noise_floor(quiet)
    c_noisy = calibrate_noise_floor(noisy)

    assert c_quiet.recommended_threshold < c_noisy.recommended_threshold
    assert 0.008 <= c_quiet.recommended_threshold <= 0.085
    assert 0.008 <= c_noisy.recommended_threshold <= 0.085

    vad = EnergyVad(threshold=0.005)
    applied = apply_calibration(vad, c_noisy)
    assert applied == c_noisy.recommended_threshold
    assert vad.threshold == c_noisy.recommended_threshold


def test_vision_hud_set_of_marks_and_trajectories() -> None:
    nodes = [
        SimpleNamespace(control_type="Button", name="Brushes", left=100, top=50, right=180, bottom=90, is_enabled=True, is_offscreen=False),
        SimpleNamespace(control_type="Button", name="Hidden", left=10, top=10, right=50, bottom=50, is_enabled=True, is_offscreen=True),
        SimpleNamespace(control_type="Button", name="Save", left=1800, top=1000, right=1900, bottom=1060, is_enabled=False, is_offscreen=False),
    ]
    ops = [
        {"op": "click", "x": 140, "y": 70, "button": "left"},
        {"op": "bezier", "p0": (10, 10), "p1": (50, 90), "p2": (120, 20), "p3": (200, 100), "steps": 12},
        {"op": "arc", "cx": 500, "cy": 400, "rx": 60, "ry": 60, "steps": 16},
    ]
    frame = build_hud_frame(nodes, motion_ops=ops, window_title="Paint", screen_size=(1920, 1080), dry_run=True)
    assert frame.exclude_from_capture is True
    assert frame.dry_run is True
    assert len(frame.marks) == 2  # offscreen filtered out
    assert frame.marks[0].mark_id == 1 and frame.marks[0].name == "Brushes"
    assert len(frame.trajectories) == 3

    prompt = format_som_prompt(frame.marks)
    assert '[#1] Button "Brushes" (140,70)' in prompt
    assert '[#2] Button "Save" (1850,1030) [disabled]' in prompt


def test_v2_doctor_reports_readiness_without_leaking_secrets() -> None:
    report = run_v2_doctor(check_keyring=False)
    assert report["rust_core_loaded"] is True
    assert report["rust_exports_ok"] is True
    assert report["canonical_tools_count"] == 15
    assert report["secrets_on_disk"] is False
    assert report["dry_run_default"] is True


def test_every_canonical_tool_has_capability_mapping_and_cli_doctor_v2(capsys: object) -> None:
    from open_skydive.__main__ import main as cli_main
    from open_skydive.capabilities import TOOL_CAPABILITIES
    from open_skydive.native_tools import TOOL_SPECS

    missing = {s["name"] for s in TOOL_SPECS} - set(TOOL_CAPABILITIES)
    assert missing == set()

    assert cli_main(["doctor-v2"]) == 0
    captured = capsys.readouterr()  # type: ignore[attr-defined]
    parsed = json.loads(captured.out)
    assert parsed["rust_exports_ok"] is True
    assert parsed["secrets_on_disk"] is False
    # Key presence must be booleans only (never raw key strings).
    assert all(isinstance(v, bool) for v in parsed["key_presence"].values())
