"""Tests for the capture-excluded desktop GUI helpers and WDA_EXCLUDEFROMCAPTURE enforcement."""

from __future__ import annotations

import tkinter as tk
from pathlib import Path

from open_skydive.config import AppConfig, load_config, save_config
from open_skydive.gui import (
    PREVIEW_H,
    PREVIEW_W,
    _get_top_level_hwnd,
    exclude_window_from_capture,
    key_presence_snapshot,
    render_preview_image,
    save_key_from_ui,
)
from open_skydive.keys import clear_redaction_registry


class _InMemoryKeyring:
    def __init__(self) -> None:
        self.store: dict[tuple[str, str], str] = {}

    def set_password(self, service: str, username: str, password: str) -> None:
        self.store[(service, username)] = password

    def get_password(self, service: str, username: str) -> str | None:
        return self.store.get((service, username))


def test_gui_key_save_writes_zero_files_and_hides_values(tmp_path: Path, monkeypatch) -> None:
    clear_redaction_registry()
    monkeypatch.chdir(tmp_path)
    kr = _InMemoryKeyring()

    ok, msg = save_key_from_ui("groq", "   ", keyring_backend=kr)
    assert ok is False
    assert "Enter" in msg

    secret = "gsk_" + "GUI_SECRET_KEY_1234567890"
    ok2, msg2 = save_key_from_ui("groq", secret, keyring_backend=kr)
    assert ok2 is True
    assert secret not in msg2
    assert list(tmp_path.rglob("*")) == []

    snap = key_presence_snapshot(keyring_backend=kr)
    assert snap == {
        "gemini": False,
        "openai": False,
        "anthropic": False,
        "groq": True,
        "openrouter": False,
        "hf": False,
    }
    clear_redaction_registry()


def test_exclude_window_from_capture_on_hidden_tk_root() -> None:
    root = tk.Tk()
    root.withdraw()
    try:
        hwnd = _get_top_level_hwnd(root)
        assert hwnd != 0
        assert exclude_window_from_capture(hwnd) is True
    finally:
        root.destroy()


def test_render_preview_image_with_crosshair_and_config_save(tmp_path: Path) -> None:
    import io

    from PIL import Image

    buf = io.BytesIO()
    Image.new("RGB", (1280, 720), (30, 40, 55)).save(buf, format="JPEG", quality=72)
    thumb = render_preview_image(buf.getvalue(), target_xy=(640, 360), label="Save")
    assert thumb.size == (PREVIEW_W, PREVIEW_H)

    cfg = AppConfig()
    cfg.models.provider = "local_vlm"
    cfg_path = tmp_path / "config.toml"
    save_config(cfg, cfg_path)
    text = cfg_path.read_text(encoding="utf-8")
    assert "api_key" not in text
    assert load_config(cfg_path).models.provider == "local_vlm"


def test_crop_rgba_from_jpeg_sizes_and_edge_clamping() -> None:
    import io

    from PIL import Image

    from open_skydive.gui import crop_rgba_from_jpeg

    buf = io.BytesIO()
    Image.new("RGB", (640, 360), (10, 20, 30)).save(buf, format="JPEG", quality=75)
    jpg = buf.getvalue()
    assert len(crop_rgba_from_jpeg(jpg, 320, 180, 256)) == 256 * 256 * 4
    assert len(crop_rgba_from_jpeg(jpg, 0, 0, 64)) == 64 * 64 * 4
    assert len(crop_rgba_from_jpeg(jpg, 639, 359, 256)) == 256 * 256 * 4
