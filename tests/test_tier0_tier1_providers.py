"""Unit tests for Tier-0 MockProvider, Tier-1 FreeComboProvider, factory, and doctor CLI."""

from __future__ import annotations

import json
import struct
import wave
import io
from typing import Any

from open_skydive.__main__ import main
from open_skydive.anchor_snap import AnchorSnapResolver, UiaHit
from open_skydive.audio import CHUNK_SAMPLES
from open_skydive.config import AppConfig, ModelsConfig, load_config_from_dict
from open_skydive.keys import REDACTED, clear_redaction_registry
from open_skydive.loop import AgentLoop, CapturedFrame
from open_skydive.providers import FreeComboProvider, MockProvider, ToolCall, create_provider
from open_skydive.providers.free_combo import pcm16_to_wav_bytes, validate_tool_json


class _FakeUia:
    def hit_test(self, x: int, y: int) -> UiaHit | None:
        return UiaHit(center_x=x, center_y=y, left=x - 10, top=y - 10, right=x + 10, bottom=y + 10, name="OK")


class _FakeFrames:
    def grab_if_changed(self, diff_threshold: float) -> CapturedFrame | None:
        return CapturedFrame(frame_id=1, jpeg_bytes=b"\xff\xd8JPEG", diff=0.2, capture_ms=1.0, encode_ms=1.5)

    def grab_crop_256(self, x: int, y: int) -> bytes | None:
        return bytes([0, 0, 0, 255]) * (256 * 256)

    def grab_patch_64(self, x: int, y: int) -> bytes | None:
        return bytes([0, 0, 0, 255]) * (64 * 64)


class _FakeExec:
    def __init__(self) -> None:
        self.calls: list[tuple[int, int, bool, str]] = []

    def click(self, x: int, y: int, *, button: str = "left", double: bool = False, dry_run: bool = True, label: str = "") -> float:
        self.calls.append((x, y, dry_run, label))
        return 0.2


def test_zero_billing_config_and_provider_factory() -> None:
    cfg = load_config_from_dict({})
    assert cfg.models.provider == "mock"
    assert cfg.models.fallback_stt_model == "whisper-large-v3-turbo"
    assert cfg.models.fallback_vision_model == "openrouter/free"

    assert isinstance(create_provider(ModelsConfig(provider="mock")), MockProvider)
    assert isinstance(create_provider(ModelsConfig(provider="free_combo")), FreeComboProvider)


async def test_mock_provider_runs_full_loop_without_keys() -> None:
    cfg = AppConfig()
    provider = MockProvider(
        scripted_calls=[
            ToolCall(call_id="m1", name="click_anchor", args={"x": 420, "y": 280, "label": "OK"})
        ]
    )
    exec_ = _FakeExec()
    loop = AgentLoop(
        cfg,
        provider=provider,
        resolver=AnchorSnapResolver(cfg.grounding, uia_resolver=_FakeUia()),
        frame_source=_FakeFrames(),
        input_executor=exec_,
    )
    await loop.start()
    await provider.send_frame(b"\xff\xd8JPEG", frame_id=1)
    await loop.stop("done")

    assert exec_.calls == [(420, 280, True, "OK")]
    assert provider.tool_responses[0][2]["status"] == "dry_run_click"


def test_wav_wrapper_and_tool_json_validator() -> None:
    pcm = struct.pack(f"<{CHUNK_SAMPLES}h", *([500] * CHUNK_SAMPLES))
    wav = pcm16_to_wav_bytes(pcm, 16000)
    with wave.open(io.BytesIO(wav), "rb") as wf:
        assert wf.getnchannels() == 1
        assert wf.getframerate() == 16000
        assert wf.getsampwidth() == 2

    valid = validate_tool_json('```json\n{"tool":"click_anchor","x":120,"y":240,"label":"Open menu"}\n```')
    assert valid is not None and valid.name == "click_anchor" and valid.args["x"] == 120
    assert validate_tool_json('{"tool":"click_anchor","x":"bad","y":10,"label":"x"}') is None
    assert validate_tool_json("not json") is None
    assert validate_tool_json('{"tool":"none","message":"ok"}') is None


async def test_free_combo_stt_to_vision_tool_dispatch_and_redaction() -> None:
    clear_redaction_registry()
    groq_key = "gsk_" + "FAKE_TEST_GROQ_KEY_1234567890"
    or_key = "sk-" + "or-v1-FAKE_TEST_OPENROUTER_KEY_1234567890"
    seen_calls: list[ToolCall] = []

    async def fake_stt(wav_bytes: bytes, model: str, key: str) -> str:
        assert wav_bytes.startswith(b"RIFF")
        assert model == "whisper-large-v3-turbo"
        assert key == groq_key
        return "click the Save button"

    async def fake_vision(payload: dict[str, Any], key: str) -> dict[str, Any]:
        assert key == or_key
        assert payload["model"] == "openrouter/free"
        return {
            "choices": [
                {
                    "message": {
                        "content": json.dumps({"tool": "click_anchor", "x": 640, "y": 360, "label": "Save button"})
                    }
                }
            ]
        }

    provider = FreeComboProvider(
        ModelsConfig(provider="free_combo"),
        groq_api_key=groq_key,
        openrouter_api_key=or_key,
        stt_transport=fake_stt,
        vision_transport=fake_vision,
        silence_flush_chunks=2,
    )

    async def handler(call: ToolCall) -> dict[str, Any]:
        seen_calls.append(call)
        return {"status": "dry_run_click"}

    provider.on_tool_call(handler)
    await provider.connect()
    await provider.send_frame(b"\xff\xd8JPEG", frame_id=1)

    loud = struct.pack(f"<{CHUNK_SAMPLES}h", *([7000] * CHUNK_SAMPLES))
    quiet = struct.pack(f"<{CHUNK_SAMPLES}h", *([0] * CHUNK_SAMPLES))
    for _ in range(6):
        await provider.send_audio(loud)
    for _ in range(15):
        await provider.send_audio(quiet)

    assert groq_key not in repr(provider)
    assert or_key not in repr(provider)
    assert provider.last_transcript == "click the Save button"
    assert len(seen_calls) == 1
    assert seen_calls[0].args["label"] == "Save button"
    await provider.close()
    clear_redaction_registry()


def test_doctor_command_exits_zero_without_secrets(capsys) -> None:
    assert main(["doctor", "--provider", "mock"]) == 0
    out = capsys.readouterr().out
    assert "credentials_present" in out
    assert "fallback_stt_model" in out
    assert "AQ." not in out
    assert "AIza" not in out
    assert REDACTED not in out or "AQ." not in out


async def test_free_combo_submit_text_command_and_chat_reply() -> None:
    replies = iter(
        [
            {"choices": [{"message": {"content": '{"tool": "none", "message": "hello!"}'}}]},
            {"choices": [{"message": {"content": '{"tool": "stop_agent", "reason": "user asked"}'}}]},
        ]
    )

    async def fake_vision(_payload: dict[str, Any], _key: str) -> dict[str, Any]:
        return next(replies)

    seen: list[ToolCall] = []
    provider = FreeComboProvider(
        ModelsConfig(provider="free_combo"),
        openrouter_api_key="sk-" + "or-v1-FAKE_TEST_KEY_1234567890",
        vision_transport=fake_vision,
    )

    async def handler(call: ToolCall) -> dict[str, Any]:
        seen.append(call)
        return {"status": "stopping"}

    provider.on_tool_call(handler)
    await provider.connect()
    await provider.send_frame(b"\xff\xd8JPEG", frame_id=1)

    c1 = await provider.submit_text_command("hi")
    assert c1 is None
    assert provider.last_error is None
    assert provider.last_message == "hello!"

    c2 = await provider.submit_text_command("close yourself")
    assert c2 is not None and c2.name == "stop_agent" and len(seen) == 1
    await provider.close()
    clear_redaction_registry()
