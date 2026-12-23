# open-skydive

**A fast, BYOK Windows 10/11 desktop agent that sees, listens, and acts inside a fixed memory budget — with a hardware-thread kill switch.**

`Windows 10/11` | `Rust + Python (PyO3)` | `Dry-Run by Default` | `Zero Secrets on Disk` | `Apache-2.0 License`

---

## Why open-skydive

Most desktop agents either burn cloud tokens polling full-screen video, leak API keys into `.env` files, or hallucinate pixel coordinates with no safety net. `open-skydive` splits the job cleanly:

- **Voice + diff-gated vision** only move data when audio or screen pixels actually change.
- **Any provider, one contract** — run fully offline with local CUDA weights, pair **Groq 120B + Whisper** with a **lazy local Qwen3-VL eye** at zero cost, or bring OpenAI, Anthropic, OpenRouter, or Gemini keys.
- **Deterministic Rust native layer** handles DXGI capture, TurboJPEG encoding, UI Automation snapping, DPI-aware `SendInput` clicking/typing/hotkeys/dragging, and an OS-thread kill switch that aborts mid-action in under 1 ms.

```mermaid
flowchart LR
    U["Mic + Screen"] --> R["Rust Core (DXGI / TurboJPEG / VAD)"]
    R --> P["Planner (Groq / OpenAI / Anthropic / Gemini / Local VLM)"]
    P <--> E["Lazy Local Eye (Qwen3-VL-2B CUDA)"]
    P --> G["Safety + UIA Snap (dry_run / confirm / 48px cap)"]
    G --> X["SendInput (click / type / hotkey / drag)"]
    K["Kill Switch Thread (Ctrl+Shift+X / 2x Esc)"] -. "abort" .-> X
```

---

## Quickstart

```powershell
# 1. Install
uv venv .venv
uv pip install --python .venv\Scripts\python.exe -e ".[dev,audio,local]"
.venv\Scripts\maturin.exe develop --release --manifest-path open_skydive_core\Cargo.toml

# 2. Launch the capture-excluded Control Panel GUI (dry-run ON by default)
& ".\run.ps1" gui
```

Save API keys inside the **API Keys** tab (stored strictly in Windows Credential Manager under service `"open-skydive"`). Search and download local Hugging Face models or attach folders already on disk inside the **Models & HF** tab.

Useful CLI commands:

```powershell
& ".\run.ps1" doctor --provider mock       # Preflight check (no keys required)
& ".\run.ps1" --provider groq              # Hybrid Groq 120B + Whisper + lazy local eye
& ".\run.ps1" --provider free_combo        # Groq Whisper + OpenRouter :free vision
& ".\run.ps1" --soak-seconds 30            # Live capture memory soak test
.venv\Scripts\pytest.exe -v                # Run test suite (67 tests)
```

---

## Providers

| Provider | Credentials | Voice Input | Screen Vision | Best For |
| --- | --- | --- | --- | --- |
| `groq` *(hybrid)* | `groq` | `whisper-large-v3-turbo` | Lazy `Qwen3-VL-2B` local eye | Fast multi-step planning, OS control, and zero-billing voice |
| `local_vlm` | None (offline) | CPU `faster-whisper` (`tiny.en`) | In-process `Qwen3-VL-2B` INT4 | Fully offline desktop tasks on a 4 GB GPU |
| `free_combo` | `openrouter` (+ optional `groq`) | Groq Whisper or CPU Whisper | OpenRouter `:free` with fallback | Free-tier cloud vision when endpoints are clear |
| `openai` | `openai` | CPU Whisper | `gpt-4o-mini` (or compatible URL) | Reliable cloud vision and tool use |
| `anthropic` | `anthropic` | CPU Whisper | `claude-sonnet-4-20250514` | Strong multi-step visual reasoning |
| `gemini` | `gemini` | Live bidirectional PCM | `gemini-live-1` / `duplex` | Continuous low-latency streaming + escalation |
| `mock` | None | Simulated | Simulated | Offline verification and CI |

---

## What It Can Do

- **Dynamic app launching:** Finds any installed Win32, Store/UWP, Start Menu app, or URL via `PATH`, `App Paths`, `Get-StartApps`, and `.lnk` discovery — no hardcoded app list.
- **Full desktop input:** Clicks (with Tier-1 UIA + optional `OmniParser-v2.0` snap), Unicode typing with optional `Enter`, key chords (`press_hotkey`), smooth multi-point mouse dragging (`drag_path`), geometric shapes (`draw_shape`), multi-stroke drawings (`draw_paths`), and bounded multi-turn `sequence` loops.
- **Confirmation-gated shell:** `run_shell` executes PowerShell commands only after explicit Yes/No approval in the modal dialog.

---

## Hard Engineering Guarantees

- **Zero secrets on disk:** No `.env` files, plaintext JSON keys, or tokens in `config.toml`. `SecretRedactor` scrubs active keys and known key patterns (`AIza`, `AQ.`, `sk-`, `gsk_`, `hf_`) from every log line and traceback.
- **Excluded from capture:** The Control Panel and dry-run crosshair call `SetWindowDisplayAffinity(hwnd, WDA_EXCLUDEFROMCAPTURE)` before showing.
- **Per-monitor DPI V2:** Calls `SetProcessDpiAwarenessContext(DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2)` before reading monitor bounds or injecting input.
- **Fixed ~7.3 MB hot media budget:** Two ping-pong `1280x720` RGBA buffers (~`7.04 MB`), two pre-allocated TurboJPEG scratch buffers, a `62.5 KB` circular `16 kHz` PCM buffer, and a 32-entry metadata-only trace ring.
- **Instant abort:** Dedicated Rust thread binds **`Ctrl+Shift+X`** and **double-tap `Esc`** to flip `ABORTED` (`< 1 ms`), halt mid-stroke drags, and release held modifiers.
- **Dry-run default:** No live clicks, drags, keystrokes, app launches, or shell commands fire until you explicitly uncheck `Dry-run` (or pass `--live-clicks`).

---

## Documentation

- [SECURITY.md](SECURITY.md) — threat model, prompt-injection defenses, and sandbox guidance
- [CONTRIBUTING.md](CONTRIBUTING.md) — contribution workflow and metadata-only latency checks
- [LICENSE](LICENSE) — Apache-2.0 *(optional `OmniParser-v2.0_icon_detect` weights are AGPL-3.0)*
