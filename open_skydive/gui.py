"""Polished, thread-safe, capture-excluded Windows GUI for open-skydive.

Strict concurrency & smoothness guarantees:
- ZERO Tk widget or root.after() calls from background threads (all events flow through a Queue).
- Heavy work (JPEG decode/resize, DXGI capture, model disk checks, keyring) runs off the UI thread.
- Single CaptureEngine lock prevents DXGI DuplicateOutput conflicts between Snapshot and live loop.
- Explicit session state machine (idle -> starting -> running -> stopping -> idle / error).
- Flicker-free canvas preview item reuse & exponentially smoothed 20 Hz mic level meter.
- WDA_EXCLUDEFROMCAPTURE applied & verified BEFORE showing the window (`deiconify()`).
"""

from __future__ import annotations

import asyncio
import ctypes
import io
import json
import logging
import queue
import sys
import threading
import time
import tkinter as tk
from tkinter import filedialog, messagebox, ttk
from typing import Any

from PIL import Image, ImageDraw, ImageTk

from open_skydive.audio import pcm16_rms
from open_skydive.config import AppConfig, load_config, save_config
from open_skydive.keys import delete_api_key, get_api_key, install_log_redactor, redact_text, set_api_key
from open_skydive.local_model import OmniParserIconGrounder, install_model, model_status, remove_model
from open_skydive.local_vlm_model import Qwen3VlLocalEngine, install_vlm_model, remove_vlm_model, vlm_status
from open_skydive.model_browser import download_hf_model, scan_local_models, search_hf_models

CREDENTIAL_PROVIDERS = ("gemini", "openai", "anthropic", "groq", "openrouter", "hf")
PROVIDER_CHOICES = ("mock", "local_vlm", "groq", "free_combo", "gemini", "openai", "anthropic")

WDA_EXCLUDEFROMCAPTURE = 0x00000011
PREVIEW_W, PREVIEW_H = 352, 198
TICK_MS = 50  # 20 Hz smooth UI updates

BG, CARD, ALT = "#0a0d12", "#111621", "#1a2130"
WELL, BORDER, BORDER_HI = "#0c1018", "#1e2636", "#2e3a52"
FG, MUTED = "#eef2f9", "#7f8da3"
ACCENT, ACCENT_HOV = "#5b8cff", "#739eff"
OK, OK_BG = "#2fd07a", "#0e291c"
WARN, WARN_BG = "#f5b038", "#2b200c"
DANGER, DANGER_BG, DANGER_HOV = "#ff5c63", "#2d1317", "#ff757b"
ALT_HOV = "#252f44"


def _bind_hover(widget: tk.Button, normal_bg: str, hover_bg: str) -> tk.Button:
    """Attach subtle hover color shift to a flat tk.Button."""
    widget.configure(activebackground=hover_bg, cursor="hand2")
    widget.bind("<Enter>", lambda _e: widget.configure(bg=hover_bg) if str(widget.cget("state")) != "disabled" else None)
    widget.bind("<Leave>", lambda _e: widget.configure(bg=normal_bg))
    return widget


def _make_card(parent: tk.Misc, *, padx: int = 12, pady: int = 10) -> tk.Frame:
    """Return a crisp elevated surface card with a 1px hairline border."""
    return tk.Frame(
        parent,
        bg=CARD,
        padx=padx,
        pady=pady,
        highlightbackground=BORDER,
        highlightthickness=1,
    )


def _make_entry(parent: tk.Misc, *, show: str = "", textvariable: tk.StringVar | None = None, width: int | None = None) -> tk.Entry:
    kw: dict[str, Any] = {
        "bg": WELL,
        "fg": FG,
        "insertbackground": ACCENT,
        "relief": "flat",
        "highlightthickness": 1,
        "highlightbackground": BORDER_HI,
        "highlightcolor": ACCENT,
        "font": ("Segoe UI", 9),
    }
    if show:
        kw["show"] = show
    if textvariable is not None:
        kw["textvariable"] = textvariable
    if width is not None:
        kw["width"] = width
    return tk.Entry(parent, **kw)


def exclude_window_from_capture(hwnd: int) -> bool:
    """Apply and verify Win32 WDA_EXCLUDEFROMCAPTURE on a window handle before showing."""
    if sys.platform != "win32" or not hwnd:
        return False
    user32 = ctypes.windll.user32
    if not user32.SetWindowDisplayAffinity(ctypes.c_void_p(hwnd), ctypes.c_uint(WDA_EXCLUDEFROMCAPTURE)):
        return False
    affinity = ctypes.c_uint(0)
    if not user32.GetWindowDisplayAffinity(ctypes.c_void_p(hwnd), ctypes.byref(affinity)):
        return False
    return affinity.value == WDA_EXCLUDEFROMCAPTURE


def _get_top_level_hwnd(widget: tk.Misc) -> int:
    widget.update_idletasks()
    child_id = widget.winfo_id()
    if sys.platform != "win32":
        return int(child_id)
    parent = ctypes.windll.user32.GetParent(ctypes.c_void_p(child_id))
    return int(parent) if parent else int(child_id)


def save_key_from_ui(provider: str, raw_value: str, *, keyring_backend=None) -> tuple[bool, str]:
    """Save a BYOK key to Windows Credential Manager without writing any file."""
    cleaned = raw_value.strip()
    if not cleaned:
        return False, f"Enter a {provider} key first."
    set_api_key(provider, cleaned, keyring_backend=keyring_backend)
    return True, f"Saved {provider} key to Windows Credential Manager."


def key_presence_snapshot(*, keyring_backend=None) -> dict[str, bool]:
    """Return boolean presence per provider without ever returning key strings."""
    return {
        p: bool(get_api_key(p, keyring_backend=keyring_backend, allow_ci_env=False))
        for p in CREDENTIAL_PROVIDERS
    }


def crop_rgba_from_jpeg(jpeg_bytes: bytes, center_x: int, center_y: int, size: int) -> bytes:
    """Thread-safe RGBA square patch extractor from the latest immutable JPEG bytes."""
    img = Image.open(io.BytesIO(jpeg_bytes)).convert("RGBA")
    w, h = img.size
    half = size // 2
    left = max(0, min(max(0, w - size), center_x - half))
    top = max(0, min(max(0, h - size), center_y - half))
    box = (left, top, min(w, left + size), min(h, top + size))
    patch = img.crop(box)
    if patch.size != (size, size):
        padded = Image.new("RGBA", (size, size), (0, 0, 0, 255))
        padded.paste(patch, (0, 0))
        patch = padded
    return patch.tobytes()


def render_preview_image(
    jpeg_bytes: bytes,
    *,
    width: int = PREVIEW_W,
    height: int = PREVIEW_H,
    target_xy: tuple[int, int] | None = None,
    source_size: tuple[int, int] = (1280, 720),
    label: str = "",
) -> Image.Image:
    """Decode JPEG bytes into a thumbnail with an optional red target crosshair."""
    img = Image.open(io.BytesIO(jpeg_bytes)).convert("RGB").resize((width, height), Image.Resampling.BILINEAR)
    if target_xy is not None:
        sw, sh = max(1, source_size[0]), max(1, source_size[1])
        px = max(0, min(width - 1, int(round(target_xy[0] * width / sw))))
        py = max(0, min(height - 1, int(round(target_xy[1] * height / sh))))
        d = ImageDraw.Draw(img)
        d.ellipse((px - 10, py - 10, px + 10, py + 10), outline=(255, 255, 255), width=3)
        d.ellipse((px - 10, py - 10, px + 10, py + 10), outline=(255, 50, 50), width=2)
        d.line((px - 16, py, px - 4, py), fill=(255, 50, 50), width=2)
        d.line((px + 4, py, px + 16, py), fill=(255, 50, 50), width=2)
        d.line((px, py - 16, px, py - 4), fill=(255, 50, 50), width=2)
        d.line((px, py + 4, px, py + 16), fill=(255, 50, 50), width=2)
        if label:
            tx = min(max(4, px + 12), max(4, width - 92))
            ty = max(4, py - 16)
            d.rectangle((tx - 2, ty - 1, tx + min(len(label) * 6 + 4, 92), ty + 13), fill=(18, 20, 26))
            d.text((tx, ty), label[:14], fill=(255, 220, 220))
    return img


class _QueueLogHandler(logging.Handler):
    def __init__(self, events: queue.Queue[tuple[str, Any]]) -> None:
        super().__init__()
        self._events = events

    def emit(self, record: logging.LogRecord) -> None:
        try:
            self._events.put_nowait(("log", redact_text(self.format(record))))
        except Exception:
            pass


class SkydiveGui:
    """Thread-safe capture-excluded control center."""

    def __init__(self, config: AppConfig | None = None) -> None:
        import open_skydive_core as core

        self._core = core
        self.dpi_ok = bool(core.ensure_dpi_aware())
        self.config = config if config is not None else load_config()

        # Single thread-safe queue from all workers -> main Tk thread.
        self._events: queue.Queue[tuple[str, Any]] = queue.Queue(maxsize=300)
        self._closing = False
        self._tick_after_id: str | None = None

        # Synchronized session/native resource handles.
        self._ks_lock = threading.Lock()
        self._cap_lock = threading.Lock()
        self._session_thread: threading.Thread | None = None
        self._session_loop: asyncio.AbstractEventLoop | None = None
        self._stop_requested = threading.Event()
        self._active_kill_switch: Any = None
        self._active_agent: Any = None
        self._session_state = "idle"
        self._last_drawn_trace_ts = 0.0

        # Single-slot preview cache (raw bytes kept only for re-drawing target marker).
        self._preview_lock = threading.Lock()
        self._latest_jpeg: bytes | None = None
        self._latest_meta: str = "Waiting for frame..."
        self._latest_target: tuple[int, int] | None = None
        self._latest_target_label = ""
        self._preview_photo: ImageTk.PhotoImage | None = None
        self._preview_img_id: int | None = None

        # Smoothed mic level state (written from audio thread, read from UI tick).
        self._mic_muted = False
        self._mic_rms_raw = 0.0
        self._mic_rms_smooth = 0.0
        self._mic_speech = False
        self._mic_device_map: dict[str, int | None] = {"System default": None}
        self._ptt_recording = False
        self._ptt_lock = threading.Lock()
        self._ptt_buf = bytearray()

        install_log_redactor()
        self._log_handler = _QueueLogHandler(self._events)
        self._log_handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s: %(message)s", "%H:%M:%S"))
        logging.getLogger().addHandler(self._log_handler)

        self.root = tk.Tk()
        self.root.withdraw()
        self.root.title("open-skydive — Desktop Agent")
        self.root.configure(bg=BG)
        self.root.geometry("1020x720")
        self.root.minsize(900, 650)
        self.root.protocol("WM_DELETE_WINDOW", self._on_close)

        self._build_styles()
        self._build_widgets()
        self._refresh_status_async()

        hwnd = _get_top_level_hwnd(self.root)
        self.capture_excluded = exclude_window_from_capture(hwnd)
        self.affinity_var.set("● CAPTURE HIDDEN" if self.capture_excluded else "○ CAPTURE VISIBLE")
        self.affinity_label.configure(
            fg=OK if self.capture_excluded else WARN,
            bg=OK_BG if self.capture_excluded else WARN_BG,
            highlightbackground="#1b5435" if self.capture_excluded else "#5c4314",
        )

        self.root.deiconify()
        self._tick_after_id = self.root.after(TICK_MS, self._ui_tick)

    def _emit(self, kind: str, payload: Any) -> None:
        if self._closing:
            return
        try:
            self._events.put_nowait((kind, payload))
        except queue.Full:
            pass

    def _build_styles(self) -> None:
        style = ttk.Style(self.root)
        try:
            style.theme_use("clam")
        except tk.TclError:
            pass
        style.configure(
            "TCombobox",
            fieldbackground=WELL,
            background=ALT,
            foreground=FG,
            arrowcolor=MUTED,
            bordercolor=BORDER_HI,
            lightcolor=BORDER_HI,
            darkcolor=BORDER_HI,
            padding=4,
        )
        style.map(
            "TCombobox",
            fieldbackground=[("readonly", WELL), ("disabled", CARD)],
            foreground=[("readonly", FG), ("disabled", MUTED)],
            bordercolor=[("focus", ACCENT)],
        )
        style.configure("TCheckbutton", background=CARD, foreground=FG, font=("Segoe UI", 9))
        style.map("TCheckbutton", background=[("active", CARD)], foreground=[("disabled", MUTED)])
        style.configure("TNotebook", background=BG, borderwidth=0, tabmargins=(0, 0, 0, 4))
        style.configure(
            "TNotebook.Tab",
            background=CARD,
            foreground=MUTED,
            padding=(16, 7),
            borderwidth=0,
            font=("Segoe UI", 9, "bold"),
        )
        style.map(
            "TNotebook.Tab",
            background=[("selected", ACCENT), ("active", ALT)],
            foreground=[("selected", "white"), ("active", FG)],
        )
        style.configure(
            "Vertical.TScrollbar",
            background=ALT,
            troughcolor=WELL,
            bordercolor=WELL,
            arrowcolor=MUTED,
        )
        self.root.option_add("*TCombobox*Listbox.background", WELL)
        self.root.option_add("*TCombobox*Listbox.foreground", FG)
        self.root.option_add("*TCombobox*Listbox.selectBackground", ACCENT)
        self.root.option_add("*TCombobox*Listbox.selectForeground", "white")

    def _build_widgets(self) -> None:
        # ── Top Command Header ──────────────────────────────────────────────
        hdr = tk.Frame(self.root, bg=BG)
        hdr.pack(fill="x", padx=18, pady=(12, 8))

        brand = tk.Frame(hdr, bg=BG)
        brand.pack(side="left")
        logo_dot = tk.Canvas(brand, width=12, height=12, bg=BG, highlightthickness=0)
        logo_dot.create_oval(1, 1, 11, 11, fill=ACCENT, outline="")
        logo_dot.pack(side="left", padx=(0, 8), pady=(2, 0))
        tk.Label(brand, text="open-skydive", font=("Segoe UI", 16, "bold"), bg=BG, fg=FG).pack(side="left")
        tk.Label(brand, text="DESKTOP AGENT", font=("Segoe UI", 8, "bold"), bg=BG, fg=MUTED).pack(side="left", padx=(10, 0), pady=(4, 0))

        self.state_pill = tk.Label(
            hdr, text="● IDLE", font=("Segoe UI", 8, "bold"), bg=ALT, fg=MUTED, padx=10, pady=3,
            highlightbackground=BORDER_HI, highlightthickness=1,
        )
        self.state_pill.pack(side="left", padx=(12, 0), pady=(2, 0))

        chips = tk.Frame(hdr, bg=BG)
        chips.pack(side="right")
        self.mode_chip_var = tk.StringVar(value="● DRY-RUN" if self.config.safety.dry_run else "● LIVE INPUT")
        self.mode_chip = tk.Label(
            chips,
            textvariable=self.mode_chip_var,
            font=("Segoe UI", 8, "bold"),
            bg=WARN_BG if self.config.safety.dry_run else OK_BG,
            fg=WARN if self.config.safety.dry_run else OK,
            padx=9, pady=3,
            highlightbackground="#5c4314" if self.config.safety.dry_run else "#1b5435",
            highlightthickness=1,
        )
        self.mode_chip.pack(side="right", padx=(6, 0))

        self.affinity_var = tk.StringVar(value="● CHECKING")
        self.affinity_label = tk.Label(
            chips, textvariable=self.affinity_var, font=("Segoe UI", 8, "bold"), bg=CARD, fg=OK, padx=9, pady=3,
            highlightbackground=BORDER, highlightthickness=1,
        )
        self.affinity_label.pack(side="right", padx=(6, 0))

        tk.Label(
            chips,
            text="● DPI V2" if self.dpi_ok else "○ DPI OFF",
            font=("Segoe UI", 8, "bold"),
            bg=OK_BG if self.dpi_ok else WARN_BG,
            fg=OK if self.dpi_ok else WARN,
            padx=9, pady=3,
            highlightbackground="#1b5435" if self.dpi_ok else "#5c4314",
            highlightthickness=1,
        ).pack(side="right")

        # ── Live Status Strip with Colored Left Edge ────────────────────────
        banner_wrap = tk.Frame(self.root, bg=CARD, highlightbackground=BORDER, highlightthickness=1)
        banner_wrap.pack(fill="x", padx=18, pady=(0, 10))
        self._banner_edge = tk.Frame(banner_wrap, bg=ACCENT, width=3)
        self._banner_edge.pack(side="left", fill="y")
        self.banner_var = tk.StringVar(value="Ready  ·  Ctrl+Shift+X or double-tap Esc aborts instantly")
        self.banner = tk.Label(
            banner_wrap, textvariable=self.banner_var, bg=CARD, fg=MUTED, font=("Segoe UI", 9),
            anchor="w", padx=12, pady=6,
        )
        self.banner.pack(side="left", fill="x", expand=True)

        # ── Main Two-Column Studio Workspace ────────────────────────────────
        body = tk.Frame(self.root, bg=BG)
        body.pack(fill="both", expand=True, padx=18, pady=(0, 14))
        body.columnconfigure(0, weight=5)
        body.columnconfigure(1, weight=7)
        body.rowconfigure(0, weight=1)
        left = tk.Frame(body, bg=BG)
        left.grid(row=0, column=0, sticky="nsew", padx=(0, 9))
        right = tk.Frame(body, bg=BG)
        right.grid(row=0, column=1, sticky="nsew", padx=(9, 0))

        # LEFT 1: Live Viewport
        prev_card = _make_card(left)
        prev_card.pack(fill="x", pady=(0, 10))
        ph = tk.Frame(prev_card, bg=CARD)
        ph.pack(fill="x", pady=(0, 8))
        tk.Label(ph, text="VIEWPORT", font=("Segoe UI", 8, "bold"), bg=CARD, fg=MUTED).pack(side="left")
        tk.Label(ph, text="1280×720", font=("Consolas", 8), bg=WELL, fg=MUTED, padx=6, pady=1).pack(side="left", padx=(8, 0))
        self.snap_btn = _bind_hover(
            tk.Button(
                ph, text="Snapshot", command=self._take_snapshot, bg=ALT, fg=FG,
                relief="flat", padx=10, pady=2, font=("Segoe UI", 8, "bold"),
            ),
            ALT, ALT_HOV,
        )
        self.snap_btn.pack(side="right")

        self.preview_canvas = tk.Canvas(
            prev_card, width=PREVIEW_W, height=PREVIEW_H, bg="#07090e",
            highlightthickness=1, highlightbackground=BORDER_HI,
        )
        self.preview_canvas.pack(anchor="center")
        self._preview_placeholder = self.preview_canvas.create_text(
            PREVIEW_W // 2, PREVIEW_H // 2,
            text="No frame captured\nClick Snapshot or Start Session",
            fill=MUTED, font=("Segoe UI", 9), justify="center",
        )
        self.preview_meta_var = tk.StringVar(value="Waiting for frame...")
        tk.Label(prev_card, textvariable=self.preview_meta_var, bg=CARD, fg=MUTED, font=("Consolas", 8)).pack(anchor="w", pady=(6, 0))

        # LEFT 2: Audio Studio
        audio_card = _make_card(left)
        audio_card.pack(fill="x", pady=(0, 10))
        ah = tk.Frame(audio_card, bg=CARD)
        ah.pack(fill="x", pady=(0, 8))
        tk.Label(ah, text="AUDIO STUDIO", font=("Segoe UI", 8, "bold"), bg=CARD, fg=MUTED).pack(side="left")
        self.vad_badge = tk.Label(
            ah, text="SILENT", font=("Segoe UI", 7, "bold"), bg=ALT, fg=MUTED, padx=7, pady=2,
            highlightbackground=BORDER_HI, highlightthickness=1,
        )
        self.vad_badge.pack(side="right")

        row_a = tk.Frame(audio_card, bg=CARD)
        row_a.pack(fill="x")
        self.mic_btn_var = tk.StringVar(value="Mic: ON")
        self.mic_btn = _bind_hover(
            tk.Button(
                row_a, textvariable=self.mic_btn_var, command=self._toggle_mic_mute, bg=OK, fg="#06140c",
                relief="flat", font=("Segoe UI", 9, "bold"), padx=10, pady=4, width=10,
            ),
            OK, "#4ae08f",
        )
        self.mic_btn.pack(side="left", padx=(0, 8))
        self.meter_canvas = tk.Canvas(
            row_a, height=20, bg=WELL, highlightthickness=1, highlightbackground=BORDER_HI,
        )
        self.meter_canvas.pack(side="left", fill="x", expand=True, padx=(0, 8))
        self._meter_bar = self.meter_canvas.create_rectangle(0, 0, 0, 20, fill=OK, width=0)
        for frac in (0.25, 0.5, 0.75):
            self.meter_canvas.create_line(int(140 * frac), 0, int(140 * frac), 20, fill=BG, width=1)
        self.ptt_btn_var = tk.StringVar(value="Talk")
        self.ptt_btn = _bind_hover(
            tk.Button(
                row_a, textvariable=self.ptt_btn_var, command=self._toggle_ptt, bg=ACCENT, fg="white",
                relief="flat", padx=10, pady=4, font=("Segoe UI", 8, "bold"),
            ),
            ACCENT, ACCENT_HOV,
        )
        self.ptt_btn.pack(side="right", padx=(4, 0))
        _bind_hover(
            tk.Button(
                row_a, text="Flush", command=self._flush_speaker, bg=ALT, fg=FG,
                relief="flat", padx=9, pady=4, font=("Segoe UI", 8),
            ),
            ALT, ALT_HOV,
        ).pack(side="right")

        row_dev = tk.Frame(audio_card, bg=CARD)
        row_dev.pack(fill="x", pady=(8, 0))
        tk.Label(row_dev, text="Input", bg=CARD, fg=MUTED, font=("Segoe UI", 8)).pack(side="left", padx=(0, 6))
        self.mic_device_var = tk.StringVar(value="System default")
        from open_skydive.audio_io import list_input_devices

        for idx, lbl in list_input_devices():
            self._mic_device_map[lbl] = idx
        self.mic_device_cb = ttk.Combobox(
            row_dev, textvariable=self.mic_device_var, values=tuple(self._mic_device_map.keys()), state="readonly", width=34
        )
        self.mic_device_cb.pack(side="left", fill="x", expand=True)

        row_vad = tk.Frame(audio_card, bg=CARD)
        row_vad.pack(fill="x", pady=(6, 0))
        tk.Label(row_vad, text="VAD gate", bg=CARD, fg=MUTED, font=("Segoe UI", 8)).pack(side="left", padx=(0, 6))
        self.vad_thr_var = tk.DoubleVar(value=0.010)
        self.vad_thr_lbl = tk.Label(row_vad, text="0.010", bg=WELL, fg=ACCENT, font=("Consolas", 8), padx=5, pady=1)
        self.vad_thr_lbl.pack(side="right")
        tk.Scale(
            row_vad,
            from_=0.003,
            to=0.050,
            resolution=0.001,
            orient="horizontal",
            variable=self.vad_thr_var,
            command=self._on_vad_threshold_change,
            showvalue=False,
            bg=CARD,
            troughcolor=WELL,
            activebackground=ACCENT,
            highlightthickness=0,
            sliderlength=14,
            length=120,
        ).pack(side="left", fill="x", expand=True, padx=(0, 6))

        self.audio_stats_var = tk.StringVar(value="Speaker: idle  |  Barge-ins: 0  |  Flush: —")
        tk.Label(audio_card, textvariable=self.audio_stats_var, bg=CARD, fg=MUTED, font=("Consolas", 8)).pack(anchor="w", pady=(7, 0))

        # LEFT 3: Local Engines
        m_card = _make_card(left)
        m_card.pack(fill="both", expand=True)
        mh = tk.Frame(m_card, bg=CARD)
        mh.pack(fill="x", pady=(0, 8))
        tk.Label(mh, text="LOCAL ENGINES", font=("Segoe UI", 8, "bold"), bg=CARD, fg=MUTED).pack(side="left")
        _bind_hover(
            tk.Button(
                mh, text="Refresh", command=self._refresh_status_async, bg=ALT, fg=MUTED,
                relief="flat", padx=8, pady=1, font=("Segoe UI", 8),
            ),
            ALT, ALT_HOV,
        ).pack(side="right")

        omni_box = tk.Frame(m_card, bg=WELL, padx=8, pady=6, highlightbackground=BORDER, highlightthickness=1)
        omni_box.pack(fill="x", pady=(0, 6))
        self.omni_var = tk.StringVar(value="OmniParser-v2.0: checking...")
        tk.Label(omni_box, textvariable=self.omni_var, bg=WELL, fg=FG, font=("Segoe UI", 8), wraplength=320, justify="left").pack(anchor="w")
        ob = tk.Frame(omni_box, bg=WELL)
        ob.pack(anchor="w", pady=(5, 0))
        for lbl, act in (("Install", "install"), ("Bench", "benchmark"), ("Remove", "remove")):
            _bind_hover(
                tk.Button(ob, text=lbl, command=lambda a=act: self._run_model_task("omni", a), bg=ALT, fg=FG, relief="flat", padx=9, pady=2, font=("Segoe UI", 8)),
                ALT, ALT_HOV,
            ).pack(side="left", padx=(0, 5))

        vlm_box = tk.Frame(m_card, bg=WELL, padx=8, pady=6, highlightbackground=BORDER, highlightthickness=1)
        vlm_box.pack(fill="x")
        self.vlm_var = tk.StringVar(value="Qwen3-VL-2B INT4: checking...")
        tk.Label(vlm_box, textvariable=self.vlm_var, bg=WELL, fg=FG, font=("Segoe UI", 8), wraplength=320, justify="left").pack(anchor="w")
        vb = tk.Frame(vlm_box, bg=WELL)
        vb.pack(anchor="w", pady=(5, 0))
        for lbl, act in (("Install", "install"), ("Bench", "benchmark"), ("Remove", "remove")):
            _bind_hover(
                tk.Button(vb, text=lbl, command=lambda a=act: self._run_model_task("vlm", a), bg=ALT, fg=FG, relief="flat", padx=9, pady=2, font=("Segoe UI", 8)),
                ALT, ALT_HOV,
            ).pack(side="left", padx=(0, 5))

        # ── RIGHT: Tabbed Studio Hub ────────────────────────────────────────
        nb = ttk.Notebook(right)
        nb.pack(fill="both", expand=True)
        tab_ctrl = tk.Frame(nb, bg=BG, pady=6)
        tab_models = tk.Frame(nb, bg=BG, pady=6)
        tab_keys = tk.Frame(nb, bg=BG, pady=6)
        nb.add(tab_ctrl, text="Control")
        nb.add(tab_models, text="Models & HF")
        nb.add(tab_keys, text="API Keys")

        # ── TAB 1: Control ──────────────────────────────────────────────────
        cfg_card = _make_card(tab_ctrl)
        cfg_card.pack(fill="x", pady=(0, 10))
        ch = tk.Frame(cfg_card, bg=CARD)
        ch.grid(row=0, column=0, columnspan=4, sticky="ew", pady=(0, 8))
        tk.Label(ch, text="SESSION", font=("Segoe UI", 8, "bold"), bg=CARD, fg=MUTED).pack(side="left")
        _bind_hover(
            tk.Button(ch, text="Save config.toml", command=self._save_settings, bg=ALT, fg=FG, relief="flat", padx=9, pady=2, font=("Segoe UI", 8)),
            ALT, ALT_HOV,
        ).pack(side="right")

        tk.Label(cfg_card, text="Provider", bg=CARD, fg=MUTED, font=("Segoe UI", 9)).grid(row=1, column=0, sticky="w")
        self.provider_var = tk.StringVar(value=self.config.models.provider)
        self.provider_cb = ttk.Combobox(cfg_card, textvariable=self.provider_var, values=PROVIDER_CHOICES, state="readonly", width=15)
        self.provider_cb.grid(row=1, column=1, sticky="w", padx=(8, 18))

        tk.Label(cfg_card, text="Grounding", bg=CARD, fg=MUTED, font=("Segoe UI", 9)).grid(row=1, column=2, sticky="w")
        self.grounding_var = tk.StringVar(value=self.config.models.grounding_mode)
        self.grounding_cb = ttk.Combobox(cfg_card, textvariable=self.grounding_var, values=("local", "cloud"), state="readonly", width=10)
        self.grounding_cb.grid(row=1, column=3, sticky="w", padx=(8, 0))

        self.dry_run_var = tk.BooleanVar(value=self.config.safety.dry_run)
        self.dry_run_chk = ttk.Checkbutton(cfg_card, text="Dry-run (crosshair only)", variable=self.dry_run_var, command=self._on_dry_run_toggle)
        self.dry_run_chk.grid(row=2, column=0, columnspan=2, sticky="w", pady=(10, 0))

        self.audio_var = tk.BooleanVar(value=True)
        self.audio_chk = ttk.Checkbutton(cfg_card, text="Enable Mic + Speaker", variable=self.audio_var)
        self.audio_chk.grid(row=2, column=2, columnspan=2, sticky="w", pady=(10, 0))

        self.duplex_var = tk.BooleanVar(value=self.config.models.full_duplex)
        self.duplex_chk = ttk.Checkbutton(cfg_card, text="Full-duplex (gemini-live-duplex-1)", variable=self.duplex_var)
        self.duplex_chk.grid(row=3, column=0, columnspan=4, sticky="w", pady=(4, 0))

        # Action Bar
        bar = tk.Frame(tab_ctrl, bg=BG)
        bar.pack(fill="x", pady=(0, 10))
        self.start_btn = _bind_hover(
            tk.Button(bar, text="Start Session", command=self._start_session, bg=ACCENT, fg="white", relief="flat", font=("Segoe UI", 10, "bold"), padx=18, pady=7),
            ACCENT, ACCENT_HOV,
        )
        self.start_btn.pack(side="left", padx=(0, 8))
        self.stop_btn = _bind_hover(
            tk.Button(bar, text="Stop", command=self._stop_session, bg=CARD, fg=FG, relief="flat", padx=14, pady=7, font=("Segoe UI", 9, "bold"), state="disabled", highlightbackground=BORDER_HI, highlightthickness=1),
            CARD, ALT,
        )
        self.stop_btn.pack(side="left", padx=(0, 8))
        _bind_hover(
            tk.Button(bar, text="Doctor", command=self._run_doctor, bg=CARD, fg=FG, relief="flat", padx=14, pady=7, font=("Segoe UI", 9), highlightbackground=BORDER_HI, highlightthickness=1),
            CARD, ALT,
        ).pack(side="left")
        _bind_hover(
            tk.Button(bar, text="ABORT", command=self._abort_now, bg=DANGER, fg="white", relief="flat", font=("Segoe UI", 10, "bold"), padx=18, pady=7),
            DANGER, DANGER_HOV,
        ).pack(side="right")

        # Command Palette Bar
        cmd_card = _make_card(tab_ctrl, padx=10, pady=8)
        cmd_card.pack(fill="x", pady=(0, 10))
        tk.Label(cmd_card, text=">", bg=CARD, fg=ACCENT, font=("Consolas", 11, "bold")).pack(side="left", padx=(2, 8))
        self.cmd_entry = _make_entry(cmd_card)
        self.cmd_entry.pack(side="left", fill="x", expand=True, padx=(0, 8), ipady=5)
        self.cmd_entry.bind("<Return>", lambda _e: self._send_command())
        _bind_hover(
            tk.Button(cmd_card, text="Send", command=self._send_command, bg=ACCENT, fg="white", relief="flat", font=("Segoe UI", 9, "bold"), padx=16, pady=4),
            ACCENT, ACCENT_HOV,
        ).pack(side="right")

        # Color-coded Activity Log
        log_card = _make_card(tab_ctrl, padx=10, pady=9)
        log_card.pack(fill="both", expand=True)
        lh = tk.Frame(log_card, bg=CARD)
        lh.pack(fill="x", pady=(0, 6))
        tk.Label(lh, text="ACTIVITY LOG", font=("Segoe UI", 8, "bold"), bg=CARD, fg=MUTED).pack(side="left")
        _bind_hover(
            tk.Button(lh, text="Clear", command=self._clear_log, bg=ALT, fg=MUTED, relief="flat", padx=7, pady=1, font=("Segoe UI", 7)),
            ALT, ALT_HOV,
        ).pack(side="right", padx=(6, 0))
        self.telemetry_var = tk.StringVar(value="frames=0 | encode=— | rtt=— | est=$0.0000")
        tk.Label(lh, textvariable=self.telemetry_var, font=("Consolas", 8), bg=WELL, fg=ACCENT, padx=7, pady=1).pack(side="right")

        log_wrap = tk.Frame(log_card, bg=WELL, highlightbackground=BORDER, highlightthickness=1)
        log_wrap.pack(fill="both", expand=True)
        self.log_text = tk.Text(
            log_wrap, height=10, bg=WELL, fg="#c9d4e3", font=("Consolas", 8),
            relief="flat", state="disabled", wrap="word", padx=8, pady=6, borderwidth=0,
        )
        log_sb = ttk.Scrollbar(log_wrap, orient="vertical", command=self.log_text.yview)
        self.log_text.configure(yscrollcommand=log_sb.set)
        log_sb.pack(side="right", fill="y")
        self.log_text.pack(side="left", fill="both", expand=True)
        # Semantic syntax tags for live log clarity
        self.log_text.tag_configure("cmd", foreground="#79b8ff")
        self.log_text.tag_configure("heard", foreground="#c69eff")
        self.log_text.tag_configure("assistant", foreground="#dff7e8")
        self.log_text.tag_configure("eye", foreground="#68d5f5")
        self.log_text.tag_configure("ok", foreground=OK)
        self.log_text.tag_configure("warn", foreground=WARN)
        self.log_text.tag_configure("err", foreground=DANGER)
        self.log_text.tag_configure("dim", foreground=MUTED)

        # ── TAB 2: Models & Hugging Face Hub ────────────────────────────────
        self._discovered_models: list[Any] = []
        self._hf_hits: list[Any] = []
        self._extra_model_dirs: list[str] = []

        loc_card = _make_card(tab_models, padx=12, pady=10)
        loc_card.pack(fill="both", expand=True, pady=(0, 10))
        loc_h = tk.Frame(loc_card, bg=CARD)
        loc_h.pack(fill="x", pady=(0, 6))
        tk.Label(loc_h, text="LOCAL DISCOVERED MODELS", font=("Segoe UI", 8, "bold"), bg=CARD, fg=MUTED).pack(side="left")
        _bind_hover(
            tk.Button(loc_h, text="Browse Folder...", command=self._browse_model_folder, bg=ALT, fg=FG, relief="flat", padx=9, pady=2, font=("Segoe UI", 8)),
            ALT, ALT_HOV,
        ).pack(side="right", padx=(5, 0))
        _bind_hover(
            tk.Button(loc_h, text="Scan", command=self._scan_local_models_async, bg=ALT, fg=FG, relief="flat", padx=9, pady=2, font=("Segoe UI", 8)),
            ALT, ALT_HOV,
        ).pack(side="right")

        self.local_list = tk.Listbox(
            loc_card, height=6, bg=WELL, fg=FG, selectbackground=ACCENT, selectforeground="white",
            relief="flat", font=("Consolas", 8), highlightthickness=1, highlightbackground=BORDER,
        )
        self.local_list.pack(fill="both", expand=True, pady=(0, 6))
        loc_b = tk.Frame(loc_card, bg=CARD)
        loc_b.pack(fill="x")
        _bind_hover(
            tk.Button(loc_b, text="Use Selected as local_vlm", command=self._use_selected_local_model, bg=ACCENT, fg="white", relief="flat", padx=12, pady=3, font=("Segoe UI", 8, "bold")),
            ACCENT, ACCENT_HOV,
        ).pack(side="left")
        self.selected_vlm_var = tk.StringVar(value=self.config.models.local_vlm_path or "(default qwen3-vl-2b-cuda-int4)")
        tk.Label(loc_b, textvariable=self.selected_vlm_var, bg=CARD, fg=MUTED, font=("Consolas", 7)).pack(side="left", padx=8)

        hf_card = _make_card(tab_models, padx=12, pady=10)
        hf_card.pack(fill="both", expand=True)
        tk.Label(hf_card, text="HUGGING FACE HUB", font=("Segoe UI", 8, "bold"), bg=CARD, fg=MUTED).pack(anchor="w", pady=(0, 6))
        hf_row = tk.Frame(hf_card, bg=CARD)
        hf_row.pack(fill="x", pady=(0, 6))
        self.hf_query_entry = _make_entry(hf_row)
        self.hf_query_entry.insert(0, "Qwen3-VL onnx")
        self.hf_query_entry.pack(side="left", fill="x", expand=True, padx=(0, 8), ipady=4)
        self.hf_query_entry.bind("<Return>", lambda _e: self._search_hf_async())
        _bind_hover(
            tk.Button(hf_row, text="Search HF", command=self._search_hf_async, bg=ACCENT, fg="white", relief="flat", padx=12, pady=3, font=("Segoe UI", 8, "bold")),
            ACCENT, ACCENT_HOV,
        ).pack(side="right")

        self.hf_list = tk.Listbox(
            hf_card, height=6, bg=WELL, fg=FG, selectbackground=ACCENT, selectforeground="white",
            relief="flat", font=("Consolas", 8), highlightthickness=1, highlightbackground=BORDER,
        )
        self.hf_list.pack(fill="both", expand=True, pady=(0, 6))
        hf_dl = tk.Frame(hf_card, bg=CARD)
        hf_dl.pack(fill="x")
        tk.Label(hf_dl, text="Subdir filter:", bg=CARD, fg=MUTED, font=("Segoe UI", 8)).pack(side="left")
        self.hf_subdir_entry = _make_entry(hf_dl, width=24)
        self.hf_subdir_entry.pack(side="left", padx=6, ipady=2)
        _bind_hover(
            tk.Button(hf_dl, text="Download Selected", command=self._download_selected_hf, bg=OK, fg="#06140c", relief="flat", padx=12, pady=3, font=("Segoe UI", 8, "bold")),
            OK, "#4ae08f",
        ).pack(side="right")

        # ── TAB 3: Universal API Keys & Model IDs ───────────────────────────
        keys_card = _make_card(tab_keys, padx=12, pady=12)
        keys_card.pack(fill="x", pady=(0, 10))
        tk.Label(keys_card, text="API KEYS  ·  WINDOWS CREDENTIAL MANAGER (ZERO FILES ON DISK)", font=("Segoe UI", 8, "bold"), bg=CARD, fg=MUTED).grid(row=0, column=0, columnspan=4, sticky="w", pady=(0, 8))
        self._key_entries: dict[str, tk.Entry] = {}
        self._key_status_vars: dict[str, tk.StringVar] = {}
        self._key_status_labels: dict[str, tk.Label] = {}
        for row, prov in enumerate(CREDENTIAL_PROVIDERS, start=1):
            tk.Label(keys_card, text=prov, width=11, anchor="w", bg=CARD, fg=FG, font=("Segoe UI", 9, "bold")).grid(row=row, column=0, sticky="w", pady=4)
            sv = tk.StringVar(value="...")
            self._key_status_vars[prov] = sv
            sl = tk.Label(keys_card, textvariable=sv, width=9, anchor="w", bg=CARD, fg=MUTED, font=("Segoe UI", 8, "bold"))
            sl.grid(row=row, column=1, sticky="w")
            self._key_status_labels[prov] = sl
            entry = _make_entry(keys_card, show="*")
            entry.grid(row=row, column=2, padx=8, pady=4, sticky="ew", ipady=3)
            self._key_entries[prov] = entry
            acts = tk.Frame(keys_card, bg=CARD)
            acts.grid(row=row, column=3, sticky="e")
            _bind_hover(
                tk.Button(acts, text="Save", command=lambda p=prov: self._save_key(p), bg=ACCENT, fg="white", relief="flat", padx=10, pady=2, font=("Segoe UI", 8, "bold")),
                ACCENT, ACCENT_HOV,
            ).pack(side="left", padx=(0, 4))
            _bind_hover(
                tk.Button(acts, text="Del", command=lambda p=prov: self._delete_key(p), bg=ALT, fg=MUTED, relief="flat", padx=8, pady=2, font=("Segoe UI", 8)),
                ALT, ALT_HOV,
            ).pack(side="left")
        keys_card.columnconfigure(2, weight=1)

        ids_card = _make_card(tab_keys, padx=12, pady=12)
        ids_card.pack(fill="x")
        tk.Label(ids_card, text="MODEL IDS (NON-SECRET)", font=("Segoe UI", 8, "bold"), bg=CARD, fg=MUTED).grid(row=0, column=0, columnspan=2, sticky="w", pady=(0, 8))
        self.openai_model_var = tk.StringVar(value=self.config.models.openai_model)
        self.openai_url_var = tk.StringVar(value=self.config.models.openai_base_url)
        self.anthropic_model_var = tk.StringVar(value=self.config.models.anthropic_model)
        self.groq_model_var = tk.StringVar(value=self.config.models.groq_model)
        self.openrouter_model_var = tk.StringVar(value=self.config.models.fallback_vision_model)
        for r, (lbl, var) in enumerate(
            (
                ("OpenAI model", self.openai_model_var),
                ("OpenAI base URL", self.openai_url_var),
                ("Anthropic model", self.anthropic_model_var),
                ("Groq model", self.groq_model_var),
                ("OpenRouter model", self.openrouter_model_var),
            ),
            start=1,
        ):
            tk.Label(ids_card, text=lbl, bg=CARD, fg=MUTED, font=("Segoe UI", 8)).grid(row=r, column=0, sticky="w", pady=3)
            _make_entry(ids_card, textvariable=var).grid(row=r, column=1, sticky="ew", padx=(10, 0), pady=3, ipady=3)
        ids_card.columnconfigure(1, weight=1)
        _bind_hover(
            tk.Button(ids_card, text="Save config.toml", command=self._save_settings, bg=ACCENT, fg="white", relief="flat", padx=14, pady=4, font=("Segoe UI", 8, "bold")),
            ACCENT, ACCENT_HOV,
        ).grid(row=6, column=1, sticky="e", pady=(10, 0))

        self._scan_local_models_async()

    # ── Main-Thread Event Loop (20 Hz, zero cross-thread Tk calls) ─────────
    def _ui_tick(self) -> None:
        if self._closing:
            return
        try:
            for _ in range(40):
                kind, payload = self._events.get_nowait()
                if kind == "log":
                    self._append_log(payload)
                elif kind == "banner":
                    text, color = payload
                    self.banner_var.set(redact_text(text))
                    self.banner.configure(fg=color)
                    self._banner_edge.configure(bg=color)
                elif kind == "state":
                    self._apply_state(payload)
                elif kind == "status":
                    self._apply_status(payload)
                elif kind == "local_models":
                    self._discovered_models = list(payload)
                    self.local_list.delete(0, "end")
                    for m in self._discovered_models:
                        self.local_list.insert("end", f"[{m.kind}] {m.name} ({m.size_mb} MB) — {m.path}")
                elif kind == "hf_hits":
                    self._hf_hits = list(payload)
                    self.hf_list.delete(0, "end")
                    for h in self._hf_hits:
                        self.hf_list.insert("end", f"{h.repo_id}  | dl={h.downloads} | ♥{h.likes}")
                elif kind == "preview":
                    thumb, meta = payload
                    self._blit_preview(thumb, meta)
                elif kind == "confirm":
                    category, reason, call, result, done = payload
                    try:
                        result[0] = bool(
                            messagebox.askyesno(
                                f"Confirm Destructive Action ({category})",
                                f"{reason}\n\nAction: {call.name} {call.args}\n\nAllow?",
                                parent=self.root,
                            )
                        )
                    finally:
                        done.set()
        except queue.Empty:
            pass

        # Smooth RMS mic meter (exponential attack/release).
        target = 0.0 if self._mic_muted else min(1.0, self._mic_rms_raw * 20.0)
        alpha = 0.55 if target > self._mic_rms_smooth else 0.20
        self._mic_rms_smooth += alpha * (target - self._mic_rms_smooth)
        mw = max(1, self.meter_canvas.winfo_width())
        color = DANGER if self._mic_rms_smooth > 0.85 else (WARN if self._mic_rms_smooth > 0.5 else OK)
        self.meter_canvas.coords(self._meter_bar, 0, 0, int(mw * self._mic_rms_smooth), 18)
        self.meter_canvas.itemconfigure(self._meter_bar, fill=color)
        if self._mic_muted:
            self.vad_badge.configure(text="MUTED", fg=WARN)
        elif self._ptt_recording:
            self.vad_badge.configure(text="REC", fg=DANGER)
        elif self._mic_speech:
            self.vad_badge.configure(text="SPEECH", fg=OK)
        else:
            self.vad_badge.configure(text="SILENT", fg=MUTED)

        # Telemetry + redraw crosshair only on NEW trace entries.
        agent = self._active_agent
        if agent is not None:
            frames = getattr(agent.provider, "frames_sent", 0)
            cost = getattr(agent.provider, "estimated_cost_usd", 0.0)
            enc_txt, rtt_txt = "—", "—"
            if agent.trace_ring:
                last = agent.trace_ring[-1]
                enc_txt = f"{last.encode_ms:.1f}ms"
                if last.ws_rtt_ms is not None:
                    rtt_txt = f"{last.ws_rtt_ms:.0f}ms"
                if last.timestamp != self._last_drawn_trace_ts:
                    self._last_drawn_trace_ts = last.timestamp
                    try:
                        act = json.loads(last.action_json)
                        if "x" in act and "y" in act:
                            self._schedule_target_overlay(int(act["x"]), int(act["y"]), str(act.get("resolution", "")))
                    except Exception:
                        pass
            self.telemetry_var.set(f"frames={frames} | encode={enc_txt} | rtt={rtt_txt} | est=${cost:.4f}")
            sp = "playing" if agent.audio.speaker.is_playing else "idle"
            fl = f"{agent.audio.last_flush_ms:.2f}ms" if agent.audio.last_flush_ms is not None else "—"
            self.audio_stats_var.set(f"Speaker: {sp} | Barge-ins: {agent.audio.barge_in_count} | Last flush: {fl}")

        self._tick_after_id = self.root.after(TICK_MS, self._ui_tick)

    def _blit_preview(self, thumb: Image.Image, meta: str) -> None:
        self._preview_photo = ImageTk.PhotoImage(thumb)
        if self._preview_img_id is None:
            self.preview_canvas.delete(self._preview_placeholder)
            self._preview_img_id = self.preview_canvas.create_image(0, 0, anchor="nw", image=self._preview_photo)
        else:
            self.preview_canvas.itemconfigure(self._preview_img_id, image=self._preview_photo)
        self.preview_meta_var.set(meta)

    def _schedule_target_overlay(self, x: int, y: int, label: str) -> None:
        with self._preview_lock:
            self._latest_target = (x, y)
            self._latest_target_label = label
            jpg = self._latest_jpeg
            meta = self._latest_meta
        if not jpg:
            return
        w, h = self.config.stream.width, self.config.stream.height

        def _render() -> None:
            try:
                thumb = render_preview_image(jpg, target_xy=(x, y), source_size=(w, h), label=label)
                self._emit("preview", (thumb, meta))
            except Exception:
                pass

        threading.Thread(target=_render, name="gui-overlay", daemon=True).start()

    def _apply_state(self, state: str) -> None:
        self._session_state = state
        palette = {
            "idle": ("● IDLE", ALT, MUTED, BORDER_HI),
            "starting": ("● STARTING", WARN_BG, WARN, "#5c4314"),
            "running": ("● RUNNING", OK_BG, OK, "#1b5435"),
            "stopping": ("● STOPPING", WARN_BG, WARN, "#5c4314"),
            "aborted": ("● ABORTED", DANGER_BG, DANGER, "#692329"),
            "error": ("● ERROR", DANGER_BG, DANGER, "#692329"),
        }
        txt, bg, fg, bdr = palette.get(state, (f"● {state.upper()}", ALT, FG, BORDER_HI))
        self.state_pill.configure(text=txt, bg=bg, fg=fg, highlightbackground=bdr)
        busy = state in ("starting", "running", "stopping")
        self.start_btn.configure(state="disabled" if busy else "normal")
        self.stop_btn.configure(state="normal" if state in ("starting", "running") else "disabled")
        self.provider_cb.configure(state="disabled" if busy else "readonly")
        self.grounding_cb.configure(state="disabled" if busy else "readonly")
        self.audio_chk.configure(state="disabled" if busy else "normal")
        self.duplex_chk.configure(state="disabled" if busy else "normal")
        self.dry_run_chk.configure(state="disabled" if busy else "normal")

    def _apply_status(self, data: dict[str, Any]) -> None:
        omni = data["omni"]
        self.omni_var.set(
            f"● OmniParser-v2.0  ·  {omni['size_mb']} MB  ·  {omni['license']}"
            if omni["installed"]
            else "○ OmniParser-v2.0  ·  Not installed"
        )
        vlm = data["vlm"]
        self.vlm_var.set(
            f"● Qwen3-VL-2B INT4  ·  {vlm['size_mb']} MB  ·  {vlm['license']}"
            if vlm["installed"]
            else "○ Qwen3-VL-2B INT4  ·  Not installed"
        )
        for prov, present in data["keys"].items():
            self._key_status_vars[prov].set("● SAVED" if present else "○ EMPTY")
            self._key_status_labels[prov].configure(fg=OK if present else MUTED)

    def _clear_log(self) -> None:
        self.log_text.configure(state="normal")
        self.log_text.delete("1.0", "end")
        self.log_text.configure(state="disabled")

    def _append_log(self, line: str) -> None:
        safe = redact_text(line)
        tag = "dim"
        if safe.startswith("> "):
            tag = "cmd"
        elif safe.startswith("Heard:"):
            tag = "heard"
        elif safe.startswith("Assistant:"):
            tag = "assistant"
        elif safe.startswith("[Eye]"):
            tag = "eye"
        elif "FAILED" in safe or "ERROR" in safe or "ABORT" in safe or "unavailable" in safe.lower():
            tag = "err"
        elif "DRY-RUN" in safe or "WARNING" in safe or "skipped" in safe.lower():
            tag = "warn"
        elif safe.startswith("Tool:") or safe.startswith("Shell OK") or "ready" in safe.lower():
            tag = "ok"
        self.log_text.configure(state="normal")
        self.log_text.insert("end", safe + "\n", tag)
        if int(self.log_text.index("end-1c").split(".")[0]) > 250:
            self.log_text.delete("1.0", "2.0")
        self.log_text.see("end")
        self.log_text.configure(state="disabled")

    # ── User Actions ───────────────────────────────────────────────────────
    def _refresh_status_async(self) -> None:
        def _worker() -> None:
            try:
                self._emit("status", {"omni": model_status(), "vlm": vlm_status(), "keys": key_presence_snapshot()})
            except Exception as exc:
                self._emit("log", f"Status refresh error: {redact_text(str(exc))}")

        threading.Thread(target=_worker, name="gui-status", daemon=True).start()

    def _on_vad_threshold_change(self, val: str) -> None:
        try:
            thr = float(val)
        except ValueError:
            return
        self.vad_thr_lbl.configure(text=f"{thr:.3f}")
        agent = self._active_agent
        if agent is not None:
            agent.audio.vad.threshold = thr
            prov_vad = getattr(agent.provider, "_vad", None)
            if prov_vad is not None:
                prov_vad.threshold = thr

    def _format_tool_outcome(self, call: Any, resp: dict[str, Any] | None) -> tuple[str, str, str]:
        status = str((resp or {}).get("status", "unknown"))
        err = (resp or {}).get("error")
        if status.startswith("dry_run"):
            return (
                f"Tool [DRY-RUN]: {call.name} {call.args} -> {status}",
                f"DRY-RUN: would {call.name} (uncheck Dry-run to execute)",
                WARN,
            )
        if status in ("launch_failed", "shell_error", "blocked_destructive", "aborted"):
            detail = f": {err}" if err else (f": {(resp or {}).get('output')}" if (resp or {}).get("output") else f" ({status})")
            return (
                f"Tool [FAILED]: {call.name} {call.args} -> {status}{detail}",
                f"{call.name} failed{detail}",
                DANGER,
            )
        if status == "shell_ok":
            out = str((resp or {}).get("output", "")).replace("\n", " | ")[:160]
            return (
                f"Shell OK: {out or '(no output)'}",
                f"Shell OK: {out[:70] or '(done)'}",
                OK,
            )
        if status == "stopping":
            return (
                f"Tool: {call.name} {call.args} -> {status}",
                f"Stopping session: {call.args.get('reason', 'requested')}",
                WARN,
            )
        return (
            f"Tool: {call.name} {call.args} -> {status}",
            f"{status}: {call.name} ({call.args.get('app') or call.args.get('label', '')})",
            OK,
        )

    def _toggle_mic_mute(self) -> None:
        self._mic_muted = not self._mic_muted
        if self._mic_muted:
            self._mic_rms_raw = 0.0
            self._mic_speech = False
            self.mic_btn_var.set("Mic: MUTED")
            self.mic_btn.configure(bg=WARN, fg="#1c1303")
        else:
            self.mic_btn_var.set("Mic: ON")
            self.mic_btn.configure(bg=OK, fg="#08140d")

    def _toggle_ptt(self) -> None:
        agent = self._active_agent
        loop = self._session_loop
        if not self._ptt_recording:
            if agent is None or loop is None or loop.is_closed():
                self._emit("banner", ("Start a session first before recording voice.", WARN))
                return
            if not hasattr(agent.provider, "transcribe_and_submit"):
                self._emit("banner", (f"Push-to-Talk works on groq & local_vlm (current: {self.config.models.provider}).", WARN))
                return
            with self._ptt_lock:
                self._ptt_buf.clear()
            self._ptt_recording = True
            self.ptt_btn_var.set("Send Voice")
            self.ptt_btn.configure(bg=DANGER)
            self._emit("banner", ("Recording voice — speak now, then click 'Send Voice'.", DANGER))
            return

        self._ptt_recording = False
        self.ptt_btn_var.set("Talk")
        self.ptt_btn.configure(bg=ACCENT)
        with self._ptt_lock:
            pcm = bytes(self._ptt_buf)
            self._ptt_buf.clear()
        if agent is None or loop is None or loop.is_closed():
            return
        self._emit("banner", (f"Transcribing {len(pcm) / 32000.0:.1f}s of audio...", ACCENT))
        asyncio.run_coroutine_threadsafe(agent.provider.transcribe_and_submit(pcm), loop)

    def _flush_speaker(self) -> None:
        agent = self._active_agent
        if agent is not None:
            ms = agent.audio.speaker.flush()
            self._append_log(f"Speaker queue flushed in {ms:.3f} ms.")
        else:
            self._append_log("No active speaker queue.")

    def _take_snapshot(self) -> None:
        if self._session_state in ("starting", "running"):
            with self._preview_lock:
                jpg = self._latest_jpeg
                xy, lbl = self._latest_target, self._latest_target_label
            if jpg:
                thumb = render_preview_image(jpg, target_xy=xy, source_size=(self.config.stream.width, self.config.stream.height), label=lbl)
                self._blit_preview(thumb, self.preview_meta_var.get())
            else:
                self._append_log("Session running — waiting for first captured frame.")
            return

        def _worker() -> None:
            if not self._cap_lock.acquire(blocking=False):
                return
            try:
                eng = self._core.CaptureEngine(self.config.stream.width, self.config.stream.height, self.config.stream.jpeg_quality)
                enc = eng.capture_if_changed(0.0, 120)
                if enc is None:
                    self._emit("banner", ("Snapshot returned no frame (desktop busy or locked).", WARN))
                    return
                with self._preview_lock:
                    self._latest_jpeg = enc.jpeg_bytes
                    xy, lbl = self._latest_target, self._latest_target_label
                thumb = render_preview_image(enc.jpeg_bytes, target_xy=xy, source_size=(self.config.stream.width, self.config.stream.height), label=lbl)
                meta = f"frame #{enc.frame_id} | cap {enc.capture_ms:.1f}ms | enc {enc.encode_ms:.1f}ms | {len(enc.jpeg_bytes)//1024}KB"
                self._emit("preview", (thumb, meta))
                self._emit("banner", (f"Snapshot OK ({meta})", OK))
            except Exception as exc:
                self._emit("banner", (f"Snapshot failed: {exc}", WARN))
                self._emit("log", f"Snapshot failed: {exc}")
            finally:
                self._cap_lock.release()

        threading.Thread(target=_worker, name="gui-snapshot", daemon=True).start()

    def _save_settings(self) -> None:
        self.config.models.provider = self.provider_var.get()
        self.config.models.grounding_mode = self.grounding_var.get()
        self.config.models.full_duplex = self.duplex_var.get()
        self.config.models.openai_model = self.openai_model_var.get().strip() or "gpt-4o-mini"
        self.config.models.openai_base_url = self.openai_url_var.get().strip() or "https://api.openai.com/v1/chat/completions"
        self.config.models.anthropic_model = self.anthropic_model_var.get().strip() or "claude-sonnet-4-20250514"
        self.config.models.groq_model = self.groq_model_var.get().strip() or "openai/gpt-oss-120b"
        self.config.models.fallback_vision_model = self.openrouter_model_var.get().strip() or "openrouter/free"
        self.config.safety.dry_run = self.dry_run_var.get()
        path = save_config(self.config)
        self._emit("banner", (f"Saved config to {path}", OK))
        self._append_log(f"Saved non-secret config to {path}")

    def _scan_local_models_async(self) -> None:
        dirs = list(self._extra_model_dirs)

        def _worker() -> None:
            try:
                found = scan_local_models(extra_dirs=dirs)
                self._emit("local_models", found)
            except Exception as exc:
                self._emit("log", f"Local model scan error: {exc}")

        threading.Thread(target=_worker, name="gui-model-scan", daemon=True).start()

    def _browse_model_folder(self) -> None:
        folder = filedialog.askdirectory(parent=self.root, title="Select folder containing downloaded models")
        if not folder:
            return
        if folder not in self._extra_model_dirs:
            self._extra_model_dirs.append(folder)
        self._emit("log", f"Scanning custom folder: {folder}")
        self._scan_local_models_async()

    def _use_selected_local_model(self) -> None:
        sel = self.local_list.curselection()
        if not sel:
            self._emit("banner", ("Select a local model from the list first.", WARN))
            return
        m = self._discovered_models[sel[0]]
        if m.kind != "onnx_genai_vlm":
            self._emit("banner", (f"{m.name} is '{m.kind}'; select an 'onnx_genai_vlm' folder for local_vlm.", WARN))
            return
        self.config.models.local_vlm_path = m.path
        self.config.models.local_vlm_model = m.name
        self.provider_var.set("local_vlm")
        self.selected_vlm_var.set(m.path)
        self._emit("log", f"Selected local VLM: {m.path}")
        self._emit("banner", (f"Selected local VLM: {m.name}", OK))

    def _search_hf_async(self) -> None:
        query = self.hf_query_entry.get().strip()
        if not query:
            return
        self._emit("banner", (f"Searching Hugging Face for {query!r}...", ACCENT))

        def _worker() -> None:
            try:
                hits = search_hf_models(query, limit=15)
                self._emit("hf_hits", hits)
                self._emit("banner", (f"Found {len(hits)} Hugging Face model(s) for {query!r}.", OK))
            except Exception as exc:
                self._emit("log", f"HF search error: {redact_text(str(exc))}")
                self._emit("banner", ("HF search failed — see log.", DANGER))

        threading.Thread(target=_worker, name="gui-hf-search", daemon=True).start()

    def _download_selected_hf(self) -> None:
        sel = self.hf_list.curselection()
        if not sel:
            self._emit("banner", ("Select a Hugging Face model first.", WARN))
            return
        repo_id = self._hf_hits[sel[0]].repo_id
        subdir = self.hf_subdir_entry.get().strip()
        self._emit("banner", (f"Downloading {repo_id} (check log)...", ACCENT))
        self._emit("log", f"Starting HF download: {repo_id} (filter={subdir or 'all'})")

        def _worker() -> None:
            try:
                dest = download_hf_model(repo_id, subdir_pattern=subdir)
                self._emit("log", f"Downloaded {repo_id} -> {dest}")
                self._emit("banner", (f"Downloaded {repo_id}!", OK))
                self._scan_local_models_async()
                self._refresh_status_async()
            except Exception as exc:
                self._emit("log", f"HF download error: {redact_text(str(exc))}")
                self._emit("banner", (f"HF download failed — see log.", DANGER))

        threading.Thread(target=_worker, name="gui-hf-dl", daemon=True).start()

    def _on_dry_run_toggle(self) -> None:
        if not self.dry_run_var.get():
            ok = messagebox.askyesno(
                "Enable Live Clicks?",
                "Disabling dry-run lets open-skydive call SendInput to click/type on your desktop.\n"
                "Destructive actions still require confirmation, and Ctrl+Shift+X / double-Esc aborts immediately.\n\nEnable live clicks?",
                parent=self.root,
            )
            if not ok:
                self.dry_run_var.set(True)
        dry = bool(self.dry_run_var.get())
        self.mode_chip_var.set("● DRY-RUN" if dry else "● LIVE INPUT")
        self.mode_chip.configure(
            bg=WARN_BG if dry else OK_BG,
            fg=WARN if dry else OK,
            highlightbackground="#5c4314" if dry else "#1b5435",
        )

    def _save_key(self, provider: str) -> None:
        entry = self._key_entries[provider]
        ok, msg = save_key_from_ui(provider, entry.get())
        entry.delete(0, "end")
        self._append_log(msg)
        self._emit("banner", (msg, OK if ok else WARN))
        if ok:
            self._refresh_status_async()

    def _delete_key(self, provider: str) -> None:
        delete_api_key(provider)
        self._key_entries[provider].delete(0, "end")
        self._append_log(f"Deleted {provider} key from Windows Credential Manager.")
        self._refresh_status_async()

    def _run_model_task(self, kind: str, action: str) -> None:
        self._emit("banner", (f"Running {kind} {action}...", ACCENT))

        def _worker() -> None:
            try:
                if kind == "omni":
                    if action == "install":
                        p = install_model()
                        self._emit("log", f"OmniParser installed: {p.name}")
                    elif action == "remove":
                        self._emit("log", "OmniParser removed." if remove_model() else "OmniParser not installed.")
                    elif action == "benchmark":
                        g = OmniParserIconGrounder(auto_install=True)
                        warm = g.warmup()
                        crop = bytes([60, 120, 200, 255]) * (256 * 256)
                        runs = []
                        for _ in range(5):
                            g.predict(crop, 256, 256, "icon")
                            runs.append(g.last_inference_ms or 0.0)
                        msg = f"OmniParser [{g.active_provider}]: warmup={warm:.1f}ms, avg={sum(runs)/len(runs):.2f}ms"
                        self._emit("log", msg)
                        self._emit("banner", (msg, OK))
                else:
                    if action == "install":
                        p = install_vlm_model()
                        self._emit("log", f"Qwen3-VL-2B installed at {p}")
                    elif action == "remove":
                        self._emit("log", "Qwen3-VL-2B removed." if remove_vlm_model() else "Qwen3-VL-2B not installed.")
                    elif action == "benchmark":
                        img = Image.new("RGB", (640, 360), (30, 34, 42))
                        d = ImageDraw.Draw(img)
                        d.rounded_rectangle((240, 150, 400, 210), radius=8, fill=(79, 140, 255))
                        d.text((295, 173), "Save", fill=(255, 255, 255))
                        buf = io.BytesIO()
                        img.save(buf, format="JPEG", quality=75)
                        t0 = time.perf_counter()
                        eng = Qwen3VlLocalEngine(auto_install=False, max_new_tokens=64)
                        load_s = time.perf_counter() - t0
                        reply = eng.generate("Respond ONLY with JSON using 0..1000 coords: tool, x, y, label.", "Click the blue Save button.", buf.getvalue(), max_new_tokens=64)
                        msg = f"Qwen3-VL-2B: load={load_s:.2f}s, {eng.last_latency_ms:.0f}ms ({eng.last_tok_per_s:.2f} tok/s)"
                        self._emit("log", f"{msg}, reply={reply}")
                        self._emit("banner", (msg, OK))
            except Exception as exc:
                self._emit("log", f"Model {kind}/{action} error: {redact_text(str(exc))}")
                self._emit("banner", (f"Model {kind} {action} failed — see log.", DANGER))
            finally:
                self._refresh_status_async()

        threading.Thread(target=_worker, name=f"model-{kind}-{action}", daemon=True).start()

    def _run_doctor(self) -> None:
        self._emit("banner", ("Running diagnostics...", ACCENT))

        def _worker() -> None:
            try:
                # Only spin up a temporary KillSwitch when no session owns it.
                if self._active_kill_switch is None:
                    ks = self._core.KillSwitch(double_tap_esc=self.config.safety.double_tap_esc)
                    try:
                        abort_ms = ks.trigger_abort()
                        ks.reset()
                    finally:
                        ks.stop()
                    kill_txt = f"{abort_ms:.3f}ms"
                else:
                    kill_txt = "active_in_session"
                hit = self._core.uia_hit_test(100, 100)
                uia_ms = f"{hit.elapsed_ms:.2f}ms" if hit else "none"
                msg = (
                    f"Doctor OK: dpi_v2={self.dpi_ok}, excluded={self.capture_excluded}, "
                    f"kill={kill_txt}, uia={uia_ms}, keys={key_presence_snapshot()}"
                )
                self._emit("log", msg)
                self._emit("banner", (f"Doctor OK — kill {kill_txt}, UIA {uia_ms}", OK))
            except Exception as exc:
                self._emit("log", f"Doctor error: {redact_text(str(exc))}")
                self._emit("banner", (f"Doctor failed: {exc}", DANGER))

        threading.Thread(target=_worker, name="gui-doctor", daemon=True).start()

    async def _confirm_destructive_modal(self, category: str, reason: str, call: Any) -> bool:
        if self._closing:
            return False
        done = threading.Event()
        result = [False]
        self._emit("confirm", (category, reason, call, result, done))
        await asyncio.to_thread(done.wait)
        return result[0]

    # ── Session Lifecycle ──────────────────────────────────────────────────
    def _start_session(self) -> None:
        if self._session_thread and self._session_thread.is_alive():
            return
        self.config.models.provider = self.provider_var.get()
        self.config.models.grounding_mode = self.grounding_var.get()
        self.config.models.full_duplex = self.duplex_var.get()
        self.config.models.openai_model = self.openai_model_var.get().strip() or "gpt-4o-mini"
        self.config.models.openai_base_url = self.openai_url_var.get().strip() or "https://api.openai.com/v1/chat/completions"
        self.config.models.anthropic_model = self.anthropic_model_var.get().strip() or "claude-sonnet-4-20250514"
        self.config.models.groq_model = self.groq_model_var.get().strip() or "openai/gpt-oss-120b"
        self.config.models.fallback_vision_model = self.openrouter_model_var.get().strip() or "openrouter/free"
        self.config.safety.dry_run = self.dry_run_var.get()
        self.config.validate()
        enable_audio = self.audio_var.get()

        self._stop_requested.clear()
        self._last_drawn_trace_ts = 0.0
        self._apply_state("starting")
        self.banner_var.set(f"Starting {self.config.models.provider} session...")
        self.banner.configure(fg=ACCENT)

        def _runner() -> None:
            from open_skydive.__main__ import NativeCaptureAdapter, NativeInputAdapter, NativeUiaAdapter
            from open_skydive.anchor_snap import AnchorSnapResolver
            from open_skydive.audio import AudioPipeline
            from open_skydive.audio_io import AudioDeviceBridge
            from open_skydive.local_model import is_installed
            from open_skydive.loop import AgentLoop
            from open_skydive.providers import create_provider

            gui_ref = self

            class _PreviewCapture(NativeCaptureAdapter):
                def grab_if_changed(self, diff_threshold: float):
                    frame = super().grab_if_changed(diff_threshold)
                    if frame is not None:
                        with gui_ref._preview_lock:
                            gui_ref._latest_jpeg = frame.jpeg_bytes
                            xy, lbl = gui_ref._latest_target, gui_ref._latest_target_label
                        # Decode & resize off the Tk main thread for zero UI jank.
                        thumb = render_preview_image(
                            frame.jpeg_bytes,
                            target_xy=xy,
                            source_size=(gui_ref.config.stream.width, gui_ref.config.stream.height),
                            label=lbl,
                        )
                        meta = f"frame #{frame.frame_id} | diff {frame.diff:.3f} | cap {frame.capture_ms:.1f}ms | enc {frame.encode_ms:.1f}ms"
                        with gui_ref._preview_lock:
                            gui_ref._latest_meta = meta
                        gui_ref._emit("preview", (thumb, meta))
                    return frame

            async def _coro() -> None:
                self._session_loop = asyncio.get_running_loop()
                ks = None
                agent = None
                bridge = None
                end_state = "idle"
                try:
                    ks = self._core.KillSwitch(double_tap_esc=self.config.safety.double_tap_esc)
                    with self._ks_lock:
                        self._active_kill_switch = ks

                    class _SharedFrameView:
                        """Thread-safe crop view backed by the latest immutable JPEG frame bytes."""

                        def __init__(self, gui: "SkydiveGui") -> None:
                            self._gui = gui

                        def grab_if_changed(self, diff_threshold: float):
                            del diff_threshold
                            return None

                        def _crop(self, x: int, y: int, size: int) -> bytes | None:
                            with self._gui._preview_lock:
                                jpg = self._gui._latest_jpeg
                            if not jpg:
                                return None
                            try:
                                return crop_rgba_from_jpeg(jpg, x, y, size)
                            except Exception:
                                return None

                        def grab_crop_256(self, x: int, y: int) -> bytes | None:
                            return self._crop(x, y, 256)

                        def grab_patch_64(self, x: int, y: int) -> bytes | None:
                            return self._crop(x, y, 64)

                    frame_view = _SharedFrameView(self)
                    grounder = None
                    if self.config.models.provider == "local_vlm":
                        self._emit("banner", ("Loading Qwen3-VL-2B INT4 on GTX 1650 (~5s)...", ACCENT))
                        self._emit("log", "Skipping OmniParser CUDA load for local_vlm (Tier-1 UIA uses 0 VRAM).")
                    elif self.config.models.provider == "groq":
                        self._emit("log", "Skipping OmniParser CUDA load for groq (reserves 4 GB VRAM for lazy local Qwen3-VL eye; Tier-1 UIA uses 0 VRAM).")
                    elif self.config.models.grounding_mode == "local" and is_installed():
                        self._emit("banner", ("Warming OmniParser-v2.0 on CUDA...", ACCENT))
                        try:
                            grounder = await asyncio.to_thread(
                                OmniParserIconGrounder, auto_install=False, max_snap_px=self.config.grounding.max_snap_px
                            )
                            if self._stop_requested.is_set() or ks.is_aborted():
                                end_state = "aborted" if ks.is_aborted() else "idle"
                                return
                            warm = await asyncio.to_thread(grounder.warmup)
                            self._emit("log", f"OmniParser ready ({grounder.active_provider}, {warm:.1f}ms)")
                        except Exception as exc:
                            grounder = None
                            self._emit("log", f"OmniParser skipped ({redact_text(str(exc))}); continuing with UIA only.")

                    if self._stop_requested.is_set() or ks.is_aborted():
                        end_state = "aborted" if ks.is_aborted() else "idle"
                        return

                    audio = AudioPipeline(vad_barge_in=self.config.audio.vad_barge_in, playback_rate_hz=self.config.audio.playback_rate_hz)
                    prov_kwargs: dict[str, Any] = {"on_audio_out": audio.speaker.enqueue}
                    if self.config.models.provider in ("groq", "local_vlm", "openai", "anthropic"):
                        prov_kwargs["on_transcript"] = lambda txt: (
                            self._emit("log", f'Heard: "{txt}"'),
                            self._emit("banner", (f'Heard: "{txt}" — thinking...', ACCENT)),
                        )
                    if self.config.models.provider in ("groq", "local_vlm"):
                        def _on_voice_resp(call: Any, msg: str, err: str | None) -> None:
                            if call is not None:
                                resp = getattr(agent.provider, "last_tool_response", None)
                                log_line, banner_txt, color = self._format_tool_outcome(call, resp)
                                self._emit("log", log_line)
                                if call.name == "stop_agent":
                                    self._stop_requested.set()
                                self._emit("banner", (banner_txt, color))
                            elif err:
                                self._emit("log", err)
                                self._emit("banner", (err, WARN))
                            elif msg:
                                self._emit("log", f"Assistant: {msg}")
                                self._emit("banner", (f"Assistant: {msg[:80]}", OK))

                        prov_kwargs["on_response"] = _on_voice_resp
                    if self.config.models.provider == "groq":
                        prov_kwargs["on_step"] = lambda msg: self._emit("log", msg)
                    provider = create_provider(self.config.models, **prov_kwargs)
                    cur_thr = float(self.vad_thr_var.get())
                    audio.vad.threshold = cur_thr
                    if getattr(provider, "_vad", None) is not None:
                        provider._vad.threshold = cur_thr
                    with self._preview_lock:
                        if self._latest_jpeg is not None and hasattr(provider, "_latest_frame_jpeg"):
                            provider._latest_frame_jpeg = self._latest_jpeg
                    resolver = AnchorSnapResolver(
                        self.config.grounding,
                        uia_resolver=NativeUiaAdapter(self._core),
                        local_grounder=grounder,
                        grounding_mode=self.config.models.grounding_mode,
                    )
                    agent = AgentLoop(
                        self.config,
                        provider=provider,
                        resolver=resolver,
                        audio=audio,
                        frame_source=frame_view,
                        kill_switch=ks,
                        input_executor=NativeInputAdapter(self._core, ks),
                        confirm_destructive=self._confirm_destructive_modal,
                    )
                    self._active_agent = agent

                    async def _mic_consumer(pcm_chunk: bytes) -> bool:
                        if self._mic_muted:
                            self._mic_rms_raw = 0.0
                            self._mic_speech = False
                            return False
                        self._mic_rms_raw = pcm16_rms(pcm_chunk)
                        if self._ptt_recording:
                            with self._ptt_lock:
                                if len(self._ptt_buf) < 16000 * 2 * 30:  # 30 s cap
                                    self._ptt_buf.extend(pcm_chunk)
                            self._mic_speech = True
                            return False
                        barge = await agent.ingest_audio_chunk(pcm_chunk)
                        self._mic_speech = bool(audio.vad._in_speech)
                        return barge

                    selected_mic_lbl = self.mic_device_var.get()
                    selected_mic_idx = self._mic_device_map.get(selected_mic_lbl)
                    await agent.start()
                    if enable_audio:
                        bridge = AudioDeviceBridge(
                            audio,
                            on_mic_chunk=_mic_consumer,
                            sample_rate_hz=self.config.audio.sample_rate_hz,
                            playback_rate_hz=self.config.audio.playback_rate_hz,
                            chunk_samples=self.config.audio.chunk_samples,
                            input_device=selected_mic_idx,
                        )
                        try:
                            bridge.start(asyncio.get_running_loop())
                            self._emit("log", f"Mic active: {selected_mic_lbl}")
                        except Exception as exc:
                            self._emit("log", f"Audio unavailable ({exc}); continuing video-only.")
                            bridge = None

                    mode = "DRY-RUN" if self.config.safety.dry_run else "LIVE SendInput"
                    self._emit("state", "running")
                    if self.config.models.provider == "local_vlm":
                        self._emit("banner", (f"Running local_vlm ({mode}) — speak or type a command.", OK))
                    else:
                        self._emit("banner", (f"Running {self.config.models.provider} ({mode})", OK))
                    sender = asyncio.create_task(agent.run_video_sender())
                    event_loop = asyncio.get_running_loop()
                    interval = 1.0 / max(1.0, self.config.stream.max_fps * 2.0)

                    # Dedicated thread owns CaptureEngine end-to-end (PyCaptureEngine is unsendable).
                    def _capture_worker() -> None:
                        cap_local = _PreviewCapture(
                            self._core,
                            self.config.stream.width,
                            self.config.stream.height,
                            self.config.stream.jpeg_quality,
                        )
                        cap_err_logged = False
                        try:
                            while agent._running and not self._stop_requested.is_set() and not ks.is_aborted():
                                if self._cap_lock.acquire(blocking=False):
                                    try:
                                        frame = cap_local.grab_if_changed(self.config.stream.luma_diff_threshold)
                                        if frame is not None and not event_loop.is_closed():
                                            def _push(fr=frame) -> None:
                                                if agent._running:
                                                    agent.video_slot.put(fr)
                                                    agent._last_frame_jpeg = fr.jpeg_bytes
                                                    agent._last_frame_meta = (fr.frame_id, fr.capture_ms, fr.encode_ms)

                                            try:
                                                event_loop.call_soon_threadsafe(_push)
                                            except RuntimeError:
                                                break
                                    except Exception as exc:
                                        if not cap_err_logged:
                                            cap_err_logged = True
                                            self._emit("log", f"Capture unavailable: {exc}")
                                            self._emit("banner", (f"Capture warning: {exc}", WARN))
                                    finally:
                                        self._cap_lock.release()
                                time.sleep(interval)
                        finally:
                            del cap_local

                    cap_thread = threading.Thread(target=_capture_worker, name="gui-capture", daemon=True)
                    cap_thread.start()
                    while agent._running and not self._stop_requested.is_set() and not ks.is_aborted():
                        await asyncio.sleep(0.05)
                    cap_thread.join(timeout=1.0)
                    sender.cancel()
                    try:
                        await sender
                    except asyncio.CancelledError:
                        pass
                    if ks.is_aborted():
                        end_state = "aborted"
                except Exception as exc:
                    end_state = "error"
                    safe = redact_text(str(exc))
                    self._emit("log", f"Session error: {safe}")
                    self._emit("banner", (f"Session error: {safe}", DANGER))
                finally:
                    if bridge is not None:
                        bridge.stop()
                    if agent is not None:
                        try:
                            await agent.stop("gui_stop")
                        except Exception:
                            pass
                        self._emit("log", f"Session stopped (traces={len(agent.trace_ring)})")
                    if ks is not None:
                        with self._ks_lock:
                            self._active_kill_switch = None
                            ks.stop()
                    self._active_agent = None
                    self._session_loop = None
                    self._mic_rms_raw = 0.0
                    self._mic_speech = False
                    if end_state == "idle":
                        self._emit("banner", ("Session stopped cleanly.", MUTED))
                    self._emit("state", end_state)

            asyncio.run(_coro())

        self._session_thread = threading.Thread(target=_runner, name="gui-session", daemon=True)
        self._session_thread.start()

    def _send_command(self) -> None:
        text = self.cmd_entry.get().strip()
        if not text:
            return
        self.cmd_entry.delete(0, "end")
        agent = self._active_agent
        loop = self._session_loop
        if agent is None or loop is None or loop.is_closed():
            self._emit("banner", ("Start a session first before sending a command.", WARN))
            return
        submit = getattr(agent.provider, "submit_text_command", None)
        if submit is None:
            self._emit("banner", (f"Provider {self.config.models.provider!r} uses voice; switch to groq, free_combo, local_vlm, openai, or anthropic for typed commands.", WARN))
            return
        self._append_log(f"> {text}")
        self._emit("banner", (f"Thinking: {text[:48]}...", ACCENT))

        async def _dispatch() -> None:
            call = await submit(text)
            if call is None:
                err = getattr(agent.provider, "last_error", None)
                msg = getattr(agent.provider, "last_message", None)
                if err:
                    self._emit("log", err)
                    self._emit("banner", (err, WARN))
                elif msg:
                    self._emit("log", f"Assistant: {msg}")
                    self._emit("banner", (f"Assistant: {msg[:80]}", OK))
                else:
                    self._emit("log", "No action emitted.")
                    self._emit("banner", ("No action emitted.", WARN))
            else:
                resp = getattr(agent.provider, "last_tool_response", None)
                log_line, banner_txt, color = self._format_tool_outcome(call, resp)
                self._emit("log", log_line)
                if call.name == "stop_agent":
                    self._stop_requested.set()
                self._emit("banner", (banner_txt, color))

        asyncio.run_coroutine_threadsafe(_dispatch(), loop)

    def _stop_session(self) -> None:
        self._stop_requested.set()
        self._apply_state("stopping")
        self._emit("banner", ("Stopping session...", WARN))

    def _abort_now(self) -> None:
        self._stop_requested.set()
        with self._ks_lock:
            ks = self._active_kill_switch
            if ks is not None:
                ms = ks.trigger_abort()
                self._append_log(f"ABORTED via GUI kill button in {ms:.3f} ms.")
                self._emit("banner", (f"ABORTED in {ms:.3f} ms.", DANGER))
            elif not self._closing:
                self._append_log("Abort requested (no active session).")

    def _on_close(self) -> None:
        if self._closing:
            return
        self._closing = True
        if self._tick_after_id is not None:
            try:
                self.root.after_cancel(self._tick_after_id)
            except tk.TclError:
                pass
            self._tick_after_id = None
        self._stop_requested.set()
        with self._ks_lock:
            if self._active_kill_switch is not None:
                self._active_kill_switch.trigger_abort()
        if self._session_thread is not None and self._session_thread.is_alive():
            self._session_thread.join(timeout=1.5)
        logging.getLogger().removeHandler(self._log_handler)
        try:
            self.root.destroy()
        except tk.TclError:
            pass

    def run(self) -> int:
        self.root.mainloop()
        return 0


def launch_gui(config: AppConfig | None = None) -> int:
    """Launch the capture-excluded open-skydive desktop control panel."""
    return SkydiveGui(config=config).run()


if __name__ == "__main__":
    raise SystemExit(launch_gui())
