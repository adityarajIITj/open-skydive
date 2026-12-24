"""Unit tests for the localhost OpenAI-compatible 2B-3B Q4 VLM provider."""

from __future__ import annotations

import json
from typing import Any

from open_skydive.config import ModelsConfig
from open_skydive.providers import LocalVlmProvider, ToolCall, create_provider


async def test_local_vlm_factory_and_tool_dispatch() -> None:
    cfg = ModelsConfig(provider="local_vlm", local_vlm_model="qwen2.5vl:3b")
    assert isinstance(create_provider(cfg), LocalVlmProvider)

    seen_calls: list[ToolCall] = []
    seen_urls: list[str] = []

    async def fake_transport(url: str, payload: dict[str, Any]) -> dict[str, Any]:
        seen_urls.append(url)
        assert payload["model"] == "qwen2.5vl:3b"
        assert payload["stream"] is False
        return {
            "choices": [
                {
                    "message": {
                        "content": json.dumps(
                            {"tool": "click_anchor", "x": 32, "y": 684, "label": "Settings gear"}
                        )
                    }
                }
            ]
        }

    provider = LocalVlmProvider(cfg, transport=fake_transport)

    async def handler(call: ToolCall) -> dict[str, Any]:
        seen_calls.append(call)
        return {"status": "dry_run_click"}

    provider.on_tool_call(handler)
    await provider.connect()
    await provider.send_frame(b"\xff\xd8JPEG", frame_id=1)
    call = await provider.submit_text_command("Click Settings gear")

    assert seen_urls == ["http://127.0.0.1:11434/v1/chat/completions"]
    assert call is not None and call.name == "click_anchor"
    assert len(seen_calls) == 1
    assert provider.last_ws_rtt_ms is not None
    await provider.close()


async def test_local_vlm_in_process_engine_dispatch() -> None:
    from open_skydive.local_vlm_model import format_qwen3_vl_prompt, vlm_status

    class _FakeEngine:
        def generate(self, system_prompt: str, user_prompt: str, image_bytes: bytes) -> str:
            assert "0..1000" in system_prompt
            assert "Save" in user_prompt
            assert image_bytes.startswith(b"\xff\xd8")
            # Normalized (500, 500) => (640, 360) on 1280x720
            return json.dumps({"tool": "click_anchor", "x": 500, "y": 500, "label": "Save button"})

    status = vlm_status()
    assert status["repo_id"] == "onnx-community/Qwen3-VL-2B-Instruct-ONNX"
    assert "<|image_pad|>" in format_qwen3_vl_prompt("sys", "usr")

    seen: list[ToolCall] = []
    provider = LocalVlmProvider(ModelsConfig(provider="local_vlm"), engine=_FakeEngine())

    async def handler(call: ToolCall) -> dict[str, Any]:
        seen.append(call)
        return {"status": "dry_run_click"}

    provider.on_tool_call(handler)
    await provider.connect()
    await provider.send_frame(b"\xff\xd8JPEG", frame_id=1)
    call = await provider.submit_text_command("Click Save")
    assert call is not None and (call.args["x"], call.args["y"]) == (640, 360)
    assert len(seen) == 1
    assert "in-process" in repr(provider)
    await provider.close()


async def test_local_vlm_reports_unreachable_server_cleanly() -> None:
    async def fail_transport(_url: str, _payload: dict[str, Any]) -> dict[str, Any]:
        raise ConnectionRefusedError("connection refused")

    provider = LocalVlmProvider(ModelsConfig(provider="local_vlm"), transport=fail_transport)
    await provider.connect()
    await provider.send_frame(b"\xff\xd8JPEG", frame_id=1)
    call = await provider.submit_text_command("Open Notepad")
    assert call is None
    assert provider.last_error is not None
    assert "in-process" in provider.last_error
    await provider.close()


async def test_local_vlm_voice_stt_and_prose_json_extraction() -> None:
    import struct

    from open_skydive.audio import CHUNK_SAMPLES
    from open_skydive.providers.free_combo import validate_tool_json

    parsed = validate_tool_json('Sure! Here is the action:\n```json\n{"tool":"type_text","text":"exit"}\n```')
    assert parsed is not None and parsed.name == "type_text" and parsed.args["text"] == "exit"

    class _FakeStt:
        def transcribe_pcm16(self, pcm_bytes: bytes) -> str:
            assert len(pcm_bytes) > 0
            return "close the powershell"

    class _FakeEngine:
        def generate(self, _sys: str, user_prompt: str, _img: bytes) -> str:
            assert "close the powershell" in user_prompt
            return 'Okay:\n```json\n{"tool": "type_text", "text": "exit"}\n```'

    heard: list[str] = []
    seen_calls: list[ToolCall] = []
    provider = LocalVlmProvider(
        ModelsConfig(provider="local_vlm"),
        engine=_FakeEngine(),
        stt=_FakeStt(),
        on_transcript=heard.append,
        silence_flush_chunks=2,
    )

    async def handler(call: ToolCall) -> dict[str, Any]:
        seen_calls.append(call)
        return {"status": "dry_run_type"}

    provider.on_tool_call(handler)
    await provider.connect()
    await provider.send_frame(b"\xff\xd8JPEG", frame_id=1)

    loud = struct.pack(f"<{CHUNK_SAMPLES}h", *([4000] * CHUNK_SAMPLES))
    quiet = struct.pack(f"<{CHUNK_SAMPLES}h", *([0] * CHUNK_SAMPLES))
    for _ in range(10):
        await provider.send_audio(loud)
    for _ in range(15):
        await provider.send_audio(quiet)

    assert heard == ["close the powershell"]
    assert len(seen_calls) == 1
    assert seen_calls[0].name == "type_text"
    assert seen_calls[0].args["text"] == "exit"
    await provider.close()


async def test_local_vlm_handles_tool_none_chat_reply() -> None:
    from open_skydive.providers.free_combo import extract_assistant_message

    assert extract_assistant_message('{"tool": "none", "message": "hello"}') == "hello"
    assert extract_assistant_message('```json\n{"tool":"none","reply":"hi there"}\n```') == "hi there"
    assert extract_assistant_message('{"tool": "click_anchor", "x": 10, "y": 20, "label": "ok"}') is None

    class _ChatEngine:
        def generate(self, _sys: str, _user: str, _img: bytes) -> str:
            return '{"tool": "none", "message": "hello"}'

    provider = LocalVlmProvider(ModelsConfig(provider="local_vlm"), engine=_ChatEngine())
    await provider.connect()
    await provider.send_frame(b"\xff\xd8JPEG", frame_id=1)
    call = await provider.submit_text_command("hi")
    assert call is None
    assert provider.last_error is None
    assert provider.last_message == "hello"
    await provider.close()


async def test_general_desktop_tools_parse_and_execute() -> None:
    from open_skydive.anchor_snap import AnchorSnapResolver
    from open_skydive.config import AppConfig
    from open_skydive.loop import AgentLoop
    from open_skydive.providers.free_combo import validate_tool_json
    from open_skydive.providers.mock import MockProvider
    from open_skydive.safety import classify_action

    hk = validate_tool_json('{"tool": "press_hotkey", "keys": ["Alt", "F4"], "label": "close window"}')
    assert hk is not None and hk.name == "press_hotkey" and hk.args["keys"] == ["alt", "f4"]

    hk_str = validate_tool_json('{"tool": "hotkey", "keys": "ctrl+shift+t"}')
    assert hk_str is not None and hk_str.args["keys"] == ["ctrl", "shift", "t"]

    oa = validate_tool_json('{"tool": "open_app", "app": "Notepad"}')
    assert oa is not None and oa.name == "open_app" and oa.args["app"].lower() == "notepad"

    sh = validate_tool_json('{"tool": "run_shell", "command": "Get-Date"}')
    assert sh is not None and sh.name == "run_shell"
    assert classify_action(action_type="run_shell", text="Get-Date").destructive is True

    sa = validate_tool_json('{"tool": "stop_agent", "reason": "user asked to close"}')
    assert sa is not None and sa.name == "stop_agent"

    tt = validate_tool_json('{"tool": "type_text", "text": "exit", "press_enter": true}')
    assert tt is not None and tt.args["press_enter"] is True

    assert classify_action(action_type="press_hotkey", text="shift+delete").destructive is True

    typed: list[str] = []
    hotkeys: list[list[str]] = []

    class _FakeExec:
        def click(self, *_a, **_kw) -> float:
            return 0.0

        def type_text(self, text: str, *, dry_run: bool = True) -> float:
            assert dry_run is True
            typed.append(text)
            return 0.1

        def press_hotkey(self, keys: list[str], *, dry_run: bool = True) -> float:
            assert dry_run is True
            hotkeys.append(keys)
            return 0.1

    cfg = AppConfig()
    agent = AgentLoop(
        config=cfg,
        provider=MockProvider(),
        resolver=AnchorSnapResolver(cfg.grounding),
        input_executor=_FakeExec(),
    )
    await agent.start()
    r1 = await agent.handle_tool_call(tt)
    r2 = await agent.handle_tool_call(hk)
    r3 = await agent.handle_tool_call(oa)
    r4 = await agent.handle_tool_call(sa)
    assert r1["status"] == "dry_run_type" and typed == ["exit\n"]
    assert r2["status"] == "dry_run_hotkey" and hotkeys == [["alt", "f4"]]
    assert r3["status"] == "dry_run_open_app" and r3["app"].lower() == "notepad"
    assert r4["status"] == "stopping"
    assert agent.stop_reason is not None and "agent_requested" in agent.stop_reason


async def test_sequence_draw_shape_and_drag_path() -> None:
    from open_skydive.anchor_snap import AnchorSnapResolver
    from open_skydive.config import AppConfig
    from open_skydive.loop import AgentLoop
    from open_skydive.providers.free_combo import validate_tool_json
    from open_skydive.providers.mock import MockProvider

    seq = validate_tool_json(
        '{"tool":"sequence","steps":['
        '{"tool":"open_app","app":"paint"},'
        '{"tool":"wait","ms":1500},'
        '{"tool":"draw_shape","shape":"circle","cx":0.5,"cy":0.55,"rx":0.12}'
        '],"label":"paint circle"}'
    )
    assert seq is not None and seq.name == "sequence" and len(seq.args["steps"]) == 3

    drags: list[list[tuple[int, int]]] = []

    class _FakeExec:
        def click(self, *_a, **_kw) -> float:
            return 0.0

        def screen_size(self) -> tuple[int, int]:
            return (1920, 1080)

        def drag_path(self, pts: list[tuple[int, int]], **_kw) -> float:
            drags.append(pts)
            return 0.5

    cfg = AppConfig()
    agent = AgentLoop(
        config=cfg,
        provider=MockProvider(),
        resolver=AnchorSnapResolver(cfg.grounding),
        input_executor=_FakeExec(),
    )
    await agent.start()
    res = await agent.handle_tool_call(seq)
    assert res["status"] == "dry_run_sequence" and res["steps_run"] == 3
    assert len(drags) == 1 and len(drags[0]) == 49  # closed 48-segment circle
    assert drags[0][0] == drags[0][-1]
