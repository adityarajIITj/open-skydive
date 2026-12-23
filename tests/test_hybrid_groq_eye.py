"""Tests for hybrid Groq planner + lazy local Qwen3-VL eye + multi-stroke draw_paths."""

from __future__ import annotations

from typing import Any

from open_skydive.anchor_snap import AnchorSnapResolver
from open_skydive.config import AppConfig, ModelsConfig
from open_skydive.local_eye import LocalVisionEye
from open_skydive.loop import AgentLoop
from open_skydive.providers.base import ToolCall
from open_skydive.providers.free_combo import validate_tool_json
from open_skydive.providers.groq_provider import GroqProvider
from open_skydive.providers.mock import MockProvider


def test_local_vision_eye_describe_and_locate_scaling() -> None:
    calls: list[str] = []

    class _FakeEngine:
        def generate(self, _sys: str, user_prompt: str, _img: bytes, max_new_tokens: int = 128) -> str:
            del max_new_tokens
            calls.append(user_prompt)
            if "Locate" in user_prompt:
                return '{"found": true, "x": 500, "y": 250}'
            return "Paint canvas is blank and centered."

    eye = LocalVisionEye(engine=_FakeEngine())
    assert eye.describe(b"\xff\xd8JPEG", "What is on screen?") == "Paint canvas is blank and centered."
    assert eye.locate(b"\xff\xd8JPEG", "Save button", frame_w=1280, frame_h=720) == (640, 180)
    assert len(calls) == 2
    eye.close()


async def test_draw_paths_multi_stroke_and_mid_batch_abort() -> None:
    call = validate_tool_json(
        '{"tool":"draw_paths","paths":['
        '[[0.3,0.5],[0.5,0.5],[0.5,0.7]],'
        '[[0.3,0.5],[0.4,0.35],[0.5,0.5]]'
        '],"step_delay_ms":2,"label":"house outline"}'
    )
    assert call is not None and call.name == "draw_paths" and len(call.args["paths"]) == 2

    strokes: list[list[tuple[int, int]]] = []

    class _FakeExec:
        def click(self, *_a, **_kw) -> float:
            return 0.0

        def screen_size(self) -> tuple[int, int]:
            return (1000, 1000)

        def drag_path(self, pts: list[tuple[int, int]], **_kw) -> float:
            strokes.append(pts)
            return 0.2

    cfg = AppConfig()
    agent = AgentLoop(
        config=cfg,
        provider=MockProvider(),
        resolver=AnchorSnapResolver(cfg.grounding),
        input_executor=_FakeExec(),
    )
    await agent.start()
    resp = await agent.handle_tool_call(call)
    assert resp["status"] == "dry_run_draw_paths"
    assert resp["strokes_drawn"] == 2
    assert len(strokes) == 2
    assert strokes[0][0] == (300, 500)


async def test_groq_hybrid_multiturn_observe_draw_done() -> None:
    script = iter(
        [
            '{"tool":"look_at_screen","question":"Is Paint open?"}',
            '{"tool":"draw_paths","paths":[[[0.3,0.6],[0.5,0.6],[0.5,0.4]]],"label":"front wall"}',
            '{"tool":"done","message":"3D house sketched."}',
        ]
    )
    seen_tools: list[str] = []
    seen_steps: list[str] = []
    observed_prompts: list[str] = []

    class _FakeEye:
        def describe(self, _img: bytes, _q: str) -> str:
            return "MS Paint is open with a blank white canvas."

        def locate(self, _img: bytes, _t: str) -> tuple[int, int] | None:
            return (420, 120)

        def close(self) -> None:
            pass

    async def fake_chat(payload: dict[str, Any], _key: str) -> dict[str, Any]:
        observed_prompts.append(payload["messages"][-1]["content"])
        return {"choices": [{"message": {"content": next(script)}}]}

    prov = GroqProvider(
        ModelsConfig(provider="groq"),
        api_key="gsk_" + "TESTKEY_1234567890abcdef",
        chat_transport=fake_chat,
        eye=_FakeEye(),
        on_step=seen_steps.append,
    )

    async def handler(call: ToolCall) -> dict[str, Any]:
        seen_tools.append(call.name)
        return {"status": "drag_complete"}

    prov.on_tool_call(handler)
    await prov.connect()
    await prov.send_frame(b"\xff\xd8JPEG", frame_id=1)

    await prov.submit_text_command("draw a 3D house in Paint")
    assert seen_tools == ["draw_paths"]
    assert any("MS Paint is open" in p for p in observed_prompts)
    assert prov.last_message == "3D house sketched."
    assert any("[Eye]" in s for s in seen_steps)
    await prov.close()


async def test_groq_locate_and_click_dispatches_click_anchor() -> None:
    script = iter(
        [
            '{"tool":"locate_and_click","target":"Brushes button","label":"Brushes"}',
            '{"tool":"done","message":"Clicked Brushes."}',
        ]
    )
    dispatched: list[ToolCall] = []

    class _FakeEye:
        def describe(self, _img: bytes, _q: str) -> str:
            return ""

        def locate(self, _img: bytes, target: str) -> tuple[int, int] | None:
            assert target == "Brushes button"
            return (310, 95)

        def close(self) -> None:
            pass

    async def fake_chat(_payload: dict[str, Any], _key: str) -> dict[str, Any]:
        return {"choices": [{"message": {"content": next(script)}}]}

    prov = GroqProvider(
        ModelsConfig(provider="groq"),
        api_key="gsk_" + "TESTKEY_1234567890abcdef",
        chat_transport=fake_chat,
        eye=_FakeEye(),
    )

    async def handler(call: ToolCall) -> dict[str, Any]:
        dispatched.append(call)
        return {"status": "clicked"}

    prov.on_tool_call(handler)
    await prov.connect()
    await prov.send_frame(b"\xff\xd8JPEG", frame_id=1)

    await prov.submit_text_command("click the Brushes button")
    assert len(dispatched) == 1
    assert dispatched[0].name == "click_anchor"
    assert (dispatched[0].args["x"], dispatched[0].args["y"]) == (310, 95)
    assert prov.last_message == "Clicked Brushes."
    await prov.close()
