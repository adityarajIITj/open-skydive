"""v2 Pre-Flight Doctor report (zero secrets, boolean key presence only)."""

from __future__ import annotations

import platform
import sys
from typing import Any

from open_skydive.keys import KEYRING_SERVICE
from open_skydive.native_tools import TOOL_SPECS
from open_skydive.skills import SkillStore, default_skills_dir

_DEFAULT_PROVIDERS = ("gemini", "openrouter", "groq", "openai", "anthropic", "hf")
_REQUIRED_V2_EXPORTS = (
    "ensure_dpi_aware",
    "KillSwitch",
    "CaptureEngine",
    "OsEventWatcher",
    "HumanYieldMonitor",
    "UiaDiffEngine",
    "run_motion_program",
    "list_windows",
    "clipboard_get_text",
)


def check_key_presence(providers: tuple[str, ...] = _DEFAULT_PROVIDERS) -> dict[str, bool]:
    """Return boolean presence only — never returns or logs secret key values."""
    presence: dict[str, bool] = {}
    try:
        import keyring
    except Exception:
        return {p: False for p in providers}
    for p in providers:
        try:
            val = keyring.get_password(KEYRING_SERVICE, f"{p}-api-key")
            presence[p] = bool(val)
        except Exception:
            presence[p] = False
    return presence


def run_v2_doctor(*, check_keyring: bool = True) -> dict[str, Any]:
    """Collect a redacted non-secret readiness report for v2.0.0."""
    rust_exports: dict[str, bool] = {}
    rust_loaded = False
    dpi_v2 = False
    screen = (0, 0)
    try:
        import open_skydive_core as core

        rust_loaded = True
        for name in _REQUIRED_V2_EXPORTS:
            rust_exports[name] = hasattr(core, name)
        dpi_v2 = bool(core.ensure_dpi_aware())
        screen = tuple(core.screen_size())
    except Exception:
        for name in _REQUIRED_V2_EXPORTS:
            rust_exports[name] = False

    skills_dir = default_skills_dir()
    skills_count = len(SkillStore(skills_dir).list_skills()) if skills_dir.exists() else 0
    key_presence = check_key_presence() if check_keyring else {}

    return {
        "version": "2.0.0-alpha",
        "python": sys.version.split()[0],
        "platform": platform.platform(),
        "rust_core_loaded": rust_loaded,
        "rust_exports_ok": all(rust_exports.values()) if rust_loaded else False,
        "rust_exports": rust_exports,
        "dpi_v2": dpi_v2,
        "screen_size": list(screen),
        "canonical_tools_count": len(TOOL_SPECS),
        "skills_dir": str(skills_dir),
        "skills_count": skills_count,
        "key_presence": key_presence,
        "secrets_on_disk": False,
        "dry_run_default": True,
    }
