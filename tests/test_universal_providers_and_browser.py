"""Unit tests for universal BYOK providers (OpenAI, Anthropic) & local/HF model browser."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from open_skydive.config import AppConfig, ModelsConfig, load_config, save_config
from open_skydive.keys import REDACTED, clear_redaction_registry, redact_text
from open_skydive.model_browser import classify_model_path, scan_local_models, search_hf_models
from open_skydive.providers import AnthropicProvider, OpenAiProvider, ToolCall, create_provider


def test_universal_provider_factory_and_key_redaction() -> None:
    clear_redaction_registry()
    assert isinstance(create_provider(ModelsConfig(provider="openai")), OpenAiProvider)
    assert isinstance(create_provider(ModelsConfig(provider="anthropic")), AnthropicProvider)

    assert redact_text("tok " + "hf_" + "AbCdEfGhIjKlMnOpQrStUvWxYz") == f"tok {REDACTED}"
    assert redact_text("key " + "sk-" + "ant-api03-1234567890abcdefghij") == f"key {REDACTED}"


async def test_openai_provider_vision_command_and_redaction() -> None:
    clear_redaction_registry()
    fake_key = "sk-" + "proj-FAKE_OPENAI_KEY_1234567890abcdef"
    seen: list[ToolCall] = []

    async def fake_transport(url: str, payload: dict[str, Any], key: str) -> dict[str, Any]:
        assert "openai.com" in url
        assert key == fake_key
        assert payload["model"] == "gpt-4o-mini"
        return {
            "choices": [
                {
                    "message": {
                        "content": 'Sure:\n```json\n{"tool":"click_anchor","x":120,"y":240,"label":"Menu"}\n```'
                    }
                }
            ]
        }

    prov = OpenAiProvider(ModelsConfig(provider="openai"), api_key=fake_key, transport=fake_transport)

    async def handler(call: ToolCall) -> dict[str, Any]:
        seen.append(call)
        return {"status": "dry_run_click"}

    prov.on_tool_call(handler)
    await prov.connect()
    await prov.send_frame(b"\xff\xd8JPEG", frame_id=1)
    call = await prov.submit_text_command("Open Menu")
    assert fake_key not in repr(prov)
    assert call is not None and call.name == "click_anchor" and len(seen) == 1
    await prov.close()
    clear_redaction_registry()


async def test_anthropic_provider_vision_command_and_redaction() -> None:
    clear_redaction_registry()
    fake_key = "sk-" + "ant-api03-FAKE_ANTHROPIC_KEY_1234567890"
    seen: list[ToolCall] = []

    async def fake_transport(payload: dict[str, Any], key: str) -> dict[str, Any]:
        assert key == fake_key
        assert payload["messages"][0]["content"][0]["type"] == "image"
        return {
            "content": [
                {"type": "text", "text": json.dumps({"tool": "type_text", "text": "hello"})}
            ]
        }

    prov = AnthropicProvider(ModelsConfig(provider="anthropic"), api_key=fake_key, transport=fake_transport)

    async def handler(call: ToolCall) -> dict[str, Any]:
        seen.append(call)
        return {"status": "dry_run_type"}

    prov.on_tool_call(handler)
    await prov.connect()
    await prov.send_frame(b"\xff\xd8JPEG", frame_id=1)
    call = await prov.submit_text_command("Type hello")
    assert fake_key not in repr(prov)
    assert call is not None and call.name == "type_text" and call.args["text"] == "hello"
    assert len(seen) == 1
    await prov.close()
    clear_redaction_registry()


def test_local_model_scanner_and_hf_search(tmp_path: Path) -> None:
    vlm_dir = tmp_path / "my-qwen-vl"
    vlm_dir.mkdir()
    (vlm_dir / "genai_config.json").write_text("{}", encoding="utf-8")
    (vlm_dir / "text.onnx").write_bytes(b"0" * 64)

    onnx_file = tmp_path / "detector.onnx"
    onnx_file.write_bytes(b"1" * 128)

    gguf_file = tmp_path / "small.gguf"
    gguf_file.write_bytes(b"2" * 256)

    assert classify_model_path(vlm_dir) == "onnx_genai_vlm"
    assert classify_model_path(onnx_file) == "onnx_detector"
    assert classify_model_path(gguf_file) == "gguf"

    found = scan_local_models(extra_dirs=[tmp_path])
    kinds = {m.name: m.kind for m in found}
    assert kinds["my-qwen-vl"] == "onnx_genai_vlm"
    assert kinds["detector.onnx"] == "onnx_detector"
    assert kinds["small.gguf"] == "gguf"

    class _FakeHfApi:
        def list_models(self, search: str, sort: str, limit: int):
            assert search == "Qwen3-VL onnx"
            assert sort == "downloads"
            return [
                SimpleNamespace(
                    id="onnx-community/Qwen3-VL-2B-Instruct-ONNX",
                    downloads=12345,
                    likes=99,
                    pipeline_tag="image-text-to-text",
                )
            ][:limit]

    hits = search_hf_models("Qwen3-VL onnx", api=_FakeHfApi())
    assert len(hits) == 1
    assert hits[0].repo_id == "onnx-community/Qwen3-VL-2B-Instruct-ONNX"
    assert hits[0].downloads == 12345


def test_config_persists_custom_local_vlm_path(tmp_path: Path) -> None:
    cfg = AppConfig()
    cfg.models.provider = "anthropic"
    cfg.models.local_vlm_path = r"C:\Models\my-vlm"
    out = save_config(cfg, tmp_path / "config.toml")
    loaded = load_config(out)
    assert loaded.models.provider == "anthropic"
    assert loaded.models.local_vlm_path == "C:/Models/my-vlm"


async def test_groq_provider_voice_chat_and_redaction() -> None:
    import struct
    from open_skydive.audio import CHUNK_SAMPLES
    from open_skydive.providers import GroqProvider

    clear_redaction_registry()
    fake_key = "gsk_" + "FAKEGROQKEY1234567890abcdefghij"
    assert redact_text(f"err {fake_key}") == f"err {REDACTED}"
    assert isinstance(create_provider(ModelsConfig(provider="groq")), GroqProvider)

    replies = iter(
        [
            {"choices": [{"message": {"content": '{"tool": "none", "message": "Hello!"}'}}]},
            {"choices": [{"message": {"content": '{"tool": "stop_agent", "reason": "user asked"}'}}]},
        ]
    )

    async def fake_stt(_wav: bytes, model: str, key: str) -> str:
        assert model == "whisper-large-v3-turbo" and key == fake_key
        return "close yourself"

    async def fake_chat(payload: dict[str, Any], key: str) -> dict[str, Any]:
        assert key == fake_key and payload["model"] == "openai/gpt-oss-120b"
        return next(replies)

    seen: list[ToolCall] = []
    heard: list[str] = []
    prov = GroqProvider(
        ModelsConfig(provider="groq"),
        api_key=fake_key,
        stt_transport=fake_stt,
        chat_transport=fake_chat,
        on_transcript=heard.append,
        silence_flush_chunks=2,
    )

    async def handler(call: ToolCall) -> dict[str, Any]:
        seen.append(call)
        return {"status": "stopping"}

    prov.on_tool_call(handler)
    await prov.connect()

    c1 = await prov.submit_text_command("hi")
    assert c1 is None and prov.last_error is None and prov.last_message == "Hello!"

    loud = struct.pack(f"<{CHUNK_SAMPLES}h", *([5000] * CHUNK_SAMPLES))
    quiet = struct.pack(f"<{CHUNK_SAMPLES}h", *([0] * CHUNK_SAMPLES))

    # A brief 2-chunk breath puff (40 ms) must NOT trigger STT.
    for _ in range(2):
        await prov.send_audio(loud)
    for _ in range(15):
        await prov.send_audio(quiet)
    assert heard == []

    # Sustained speech (22 chunks = 440 ms) DOES trigger STT and tool dispatch.
    for _ in range(22):
        await prov.send_audio(loud)
    for _ in range(15):
        await prov.send_audio(quiet)

    assert fake_key not in repr(prov)
    assert heard == ["close yourself"]
    assert len(seen) == 1 and seen[0].name == "stop_agent"
    await prov.close()
    clear_redaction_registry()
