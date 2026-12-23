"""Non-secret runtime configuration loader for open-skydive."""

from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

DEFAULT_APP_DIR_NAME = "open-skydive"
DEFAULT_CONFIG_FILENAME = "config.toml"

FORBIDDEN_SECRET_KEYS = frozenset(
    {
        "api_key",
        "apikey",
        "secret",
        "token",
        "password",
        "credential",
        "credentials",
        "private_key",
        "access_key",
    }
)


@dataclass(slots=True)
class ModelsConfig:
    provider: str = "mock"  # "mock" | "free_combo" | "local_vlm" | "groq" | "gemini" | "openai" | "anthropic"
    live_model: str = "gemini-live-1"
    escalation_model: str = "gemini-4-neon"
    deep_escalation_model: str = "gemini-4-carbon"
    full_duplex_model: str = "gemini-live-duplex-1"
    full_duplex: bool = False
    openai_model: str = "gpt-4o-mini"
    openai_base_url: str = "https://api.openai.com/v1/chat/completions"
    anthropic_model: str = "claude-sonnet-4-20250514"
    groq_model: str = "openai/gpt-oss-120b"
    fallback_stt_model: str = "whisper-large-v3-turbo"
    fallback_vision_model: str = "openrouter/free"
    local_vlm_url: str = "http://127.0.0.1:11434/v1/chat/completions"
    local_vlm_model: str = "qwen3-vl-2b-cuda-int4"
    local_vlm_path: str = ""  # Optional custom local directory picked in the model browser
    grounding_mode: str = "local"  # "local" | "cloud"

    @property
    def active_live_model(self) -> str:
        return self.full_duplex_model if self.full_duplex else self.live_model


@dataclass(slots=True)
class StreamConfig:
    width: int = 1280
    height: int = 720
    jpeg_quality: int = 72
    max_fps: float = 1.0
    luma_diff_threshold: float = 0.015
    idle_pause_seconds: float = 45.0
    session_roll_minutes: float = 12.0


@dataclass(slots=True)
class AudioConfig:
    sample_rate_hz: int = 16000
    playback_rate_hz: int = 24000
    chunk_ms: int = 20
    vad_barge_in: bool = True

    @property
    def chunk_samples(self) -> int:
        return (self.sample_rate_hz * self.chunk_ms) // 1000

    @property
    def chunk_bytes(self) -> int:
        return self.chunk_samples * 2  # int16 mono


@dataclass(slots=True)
class GroundingConfig:
    patch_size_px: int = 256
    max_snap_px: int = 48
    min_confidence: float = 0.55
    timeout_ms: int = 150
    patch_drift_threshold: float = 0.04
    max_retries_per_target: int = 2


@dataclass(slots=True)
class SafetyConfig:
    dry_run: bool = True
    kill_hotkey: str = "Ctrl+Shift+X"
    double_tap_esc: bool = True
    max_session_minutes: float = 15.0
    max_session_usd: float = 0.50
    require_confirm_destructive: bool = True


@dataclass(slots=True)
class AppConfig:
    models: ModelsConfig = field(default_factory=ModelsConfig)
    stream: StreamConfig = field(default_factory=StreamConfig)
    audio: AudioConfig = field(default_factory=AudioConfig)
    grounding: GroundingConfig = field(default_factory=GroundingConfig)
    safety: SafetyConfig = field(default_factory=SafetyConfig)

    def validate(self) -> "AppConfig":
        if self.models.provider not in ("mock", "free_combo", "local_vlm", "groq", "gemini", "openai", "anthropic"):
            raise ValueError(f"Invalid provider: {self.models.provider!r}")
        if self.models.grounding_mode not in ("local", "cloud"):
            raise ValueError(f"Invalid grounding_mode: {self.models.grounding_mode!r}")
        if self.stream.width <= 0 or self.stream.height <= 0:
            raise ValueError("Stream dimensions must be positive")
        if not (1 <= self.stream.jpeg_quality <= 100):
            raise ValueError("jpeg_quality must be in [1, 100]")
        if self.stream.max_fps <= 0:
            raise ValueError("max_fps must be positive")
        if not (0.0 <= self.stream.luma_diff_threshold <= 1.0):
            raise ValueError("luma_diff_threshold must be in [0.0, 1.0]")
        if self.audio.sample_rate_hz <= 0 or self.audio.playback_rate_hz <= 0:
            raise ValueError("Audio sample rates must be positive")
        if self.audio.chunk_ms <= 0:
            raise ValueError("Audio chunk_ms must be positive")
        if self.grounding.patch_size_px <= 0 or self.grounding.patch_size_px % 2 != 0:
            raise ValueError("patch_size_px must be a positive even integer")
        if self.grounding.max_snap_px < 0:
            raise ValueError("max_snap_px must be non-negative")
        if not (0.0 <= self.grounding.min_confidence <= 1.0):
            raise ValueError("min_confidence must be in [0.0, 1.0]")
        if self.grounding.timeout_ms <= 0:
            raise ValueError("timeout_ms must be positive")
        if not (0.0 <= self.grounding.patch_drift_threshold <= 1.0):
            raise ValueError("patch_drift_threshold must be in [0.0, 1.0]")
        if self.grounding.max_retries_per_target < 1:
            raise ValueError("max_retries_per_target must be >= 1")
        if self.safety.max_session_minutes <= 0:
            raise ValueError("max_session_minutes must be positive")
        if self.safety.max_session_usd < 0:
            raise ValueError("max_session_usd must be non-negative")
        return self


def default_config_path() -> Path:
    appdata = os.environ.get("APPDATA")
    if appdata:
        return Path(appdata) / DEFAULT_APP_DIR_NAME / DEFAULT_CONFIG_FILENAME
    return Path.home() / ".config" / DEFAULT_APP_DIR_NAME / DEFAULT_CONFIG_FILENAME


def _assert_no_secrets(data: dict[str, Any], prefix: str = "") -> None:
    for key, value in data.items():
        norm = key.lower()
        dotted = f"{prefix}.{key}" if prefix else key
        if norm in FORBIDDEN_SECRET_KEYS or norm.endswith("_api_key") or norm.endswith("_token"):
            raise ValueError(
                f"Secret key {dotted!r} is forbidden in config.toml. "
                "Store credentials in Windows Credential Manager via open_skydive.keys."
            )
        if isinstance(value, dict):
            _assert_no_secrets(value, dotted)


def _merge_section(dc_cls: type[Any], raw: dict[str, Any] | None) -> Any:
    if not raw:
        return dc_cls()
    allowed = set(dc_cls.__dataclass_fields__.keys())
    filtered = {k: v for k, v in raw.items() if k in allowed}
    return dc_cls(**filtered)


def load_config_from_dict(raw: dict[str, Any]) -> AppConfig:
    _assert_no_secrets(raw)
    cfg = AppConfig(
        models=_merge_section(ModelsConfig, raw.get("models")),
        stream=_merge_section(StreamConfig, raw.get("stream")),
        audio=_merge_section(AudioConfig, raw.get("audio")),
        grounding=_merge_section(GroundingConfig, raw.get("grounding")),
        safety=_merge_section(SafetyConfig, raw.get("safety")),
    )
    return cfg.validate()


def load_config(path: str | Path | None = None) -> AppConfig:
    cfg_path = Path(path) if path is not None else default_config_path()
    if not cfg_path.exists():
        return AppConfig().validate()
    with cfg_path.open("rb") as fh:
        raw = tomllib.load(fh)
    return load_config_from_dict(raw)


def config_to_toml(cfg: AppConfig) -> str:
    """Serialize non-secret AppConfig fields to TOML (never writes credentials)."""
    cfg.validate()
    b = lambda v: "true" if v else "false"
    return (
        "[models]\n"
        f'provider = "{cfg.models.provider}"\n'
        f'live_model = "{cfg.models.live_model}"\n'
        f'escalation_model = "{cfg.models.escalation_model}"\n'
        f'deep_escalation_model = "{cfg.models.deep_escalation_model}"\n'
        f'full_duplex_model = "{cfg.models.full_duplex_model}"\n'
        f"full_duplex = {b(cfg.models.full_duplex)}\n"
        f'openai_model = "{cfg.models.openai_model}"\n'
        f'openai_base_url = "{cfg.models.openai_base_url}"\n'
        f'anthropic_model = "{cfg.models.anthropic_model}"\n'
        f'groq_model = "{cfg.models.groq_model}"\n'
        f'fallback_stt_model = "{cfg.models.fallback_stt_model}"\n'
        f'fallback_vision_model = "{cfg.models.fallback_vision_model}"\n'
        f'local_vlm_url = "{cfg.models.local_vlm_url}"\n'
        f'local_vlm_model = "{cfg.models.local_vlm_model}"\n'
        f'local_vlm_path = "{cfg.models.local_vlm_path.replace(chr(92), "/")}"\n'
        f'grounding_mode = "{cfg.models.grounding_mode}"\n\n'
        "[stream]\n"
        f"width = {cfg.stream.width}\n"
        f"height = {cfg.stream.height}\n"
        f"jpeg_quality = {cfg.stream.jpeg_quality}\n"
        f"max_fps = {cfg.stream.max_fps}\n"
        f"luma_diff_threshold = {cfg.stream.luma_diff_threshold}\n"
        f"idle_pause_seconds = {cfg.stream.idle_pause_seconds}\n"
        f"session_roll_minutes = {cfg.stream.session_roll_minutes}\n\n"
        "[audio]\n"
        f"sample_rate_hz = {cfg.audio.sample_rate_hz}\n"
        f"playback_rate_hz = {cfg.audio.playback_rate_hz}\n"
        f"chunk_ms = {cfg.audio.chunk_ms}\n"
        f"vad_barge_in = {b(cfg.audio.vad_barge_in)}\n\n"
        "[grounding]\n"
        f"patch_size_px = {cfg.grounding.patch_size_px}\n"
        f"max_snap_px = {cfg.grounding.max_snap_px}\n"
        f"min_confidence = {cfg.grounding.min_confidence}\n"
        f"timeout_ms = {cfg.grounding.timeout_ms}\n"
        f"patch_drift_threshold = {cfg.grounding.patch_drift_threshold}\n"
        f"max_retries_per_target = {cfg.grounding.max_retries_per_target}\n\n"
        "[safety]\n"
        f"dry_run = {b(cfg.safety.dry_run)}\n"
        f'kill_hotkey = "{cfg.safety.kill_hotkey}"\n'
        f"double_tap_esc = {b(cfg.safety.double_tap_esc)}\n"
        f"max_session_minutes = {cfg.safety.max_session_minutes}\n"
        f"max_session_usd = {cfg.safety.max_session_usd}\n"
        f"require_confirm_destructive = {b(cfg.safety.require_confirm_destructive)}\n"
    )


def save_config(cfg: AppConfig, path: str | Path | None = None) -> Path:
    """Persist non-secret settings to %APPDATA%\\open-skydive\\config.toml."""
    cfg_path = Path(path) if path is not None else default_config_path()
    cfg_path.parent.mkdir(parents=True, exist_ok=True)
    content = config_to_toml(cfg)
    _assert_no_secrets(tomllib.loads(content))
    cfg_path.write_text(content, encoding="utf-8")
    return cfg_path


def default_config_toml() -> str:
    return """[models]
provider = "mock" # "mock" | "free_combo" | "gemini"
live_model = "gemini-live-1"
escalation_model = "gemini-4-neon"
fallback_stt_model = "whisper-large-v3-turbo"
fallback_vision_model = "openrouter/free"
grounding_mode = "local" # "local" | "cloud"

[stream]
width = 1280
height = 720
jpeg_quality = 72
max_fps = 1.0
luma_diff_threshold = 0.015
idle_pause_seconds = 45
session_roll_minutes = 12

[audio]
sample_rate_hz = 16000
playback_rate_hz = 24000
chunk_ms = 20
vad_barge_in = true

[grounding]
patch_size_px = 256
max_snap_px = 48
min_confidence = 0.55
timeout_ms = 150
patch_drift_threshold = 0.04
max_retries_per_target = 2

[safety]
dry_run = true
kill_hotkey = "Ctrl+Shift+X"
double_tap_esc = true
max_session_minutes = 15
max_session_usd = 0.50
require_confirm_destructive = true
"""
