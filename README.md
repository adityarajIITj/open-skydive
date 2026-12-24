# open-skydive v2

**A general-purpose, zero-shot Windows desktop OS-agent runtime — native Rust perception and motion, a Tauri v2 + WebGL Studio UI, Code-as-Action scripting, and zero-token self-healing skills.**

`Windows 10/11` | `Rust + Python (PyO3)` | `Tauri v2 + React + Three.js` | `Dry-Run by Default` | `Zero Secrets on Disk` | `Apache-2.0`

---

## What Changed in v2

v1 drove Windows through Python loops and a Tkinter panel. v2 moves OS perception, event streaming, and smooth motion into native Rust, adds a GPU-accelerated desktop studio, and gives the cloud brain full tool reach instead of hardcoded app wrappers.

- **Event-driven Rust OS runtime** (`SetWinEventHook` push stream, differential UIA graph, window/clipboard manager, Human-First Yield, expanded kill switch releasing held keys *and* mouse buttons).
- **Native Rust Motion VM** executing `bezier`, `arc`, `polyline`, `scroll`, `type_burst`, and `hotkey` sequences at timer precision with instant mid-stroke abort.
- **Code-as-Action SDK (`skydive`)** allowing one planner turn to run AST-verified, capability-gated Python geometry and verification scripts instead of dozens of round-trips.
- **Watch-Once compiled skills** turning verified runs into multi-anchor self-healing JSON packs (AutomationId, ControlType, Name, parent, fingerprint, and relative window coordinates) that replay at **0 LLM tokens**.
- **Event-driven automations & time-travel undo** binding OS events to compiled skills with cooldowns and a redacted metadata-only rollback journal.
- **Bidirectional MCP bridge & live web research** connecting external app MCP servers (Blender, Figma, GitHub, Playwright), exposing `open-skydive` as a safe stdio MCP server, and looking up docs for unfamiliar apps on demand.
- **Tauri v2 Studio UI** built with React, TypeScript, Tailwind CSS, Framer Motion, and custom Three.js WebGL shaders, protected with `WDA_EXCLUDEFROMCAPTURE` before window show.

```mermaid
flowchart LR
    UI["Tauri v2 Studio UI<br/>React / Tailwind / Framer Motion / Three.js"] <-->|"Typed IPC"| CORE["Rust Core (open_skydive_core)<br/>DXGI / UIA Diff / WinEventHook / Motion VM"]
    CORE -->|"Events + Diffs"| BRAIN["Orchestrator (Python)<br/>Native Tools / Smart Router / Context Graph"]
    BRAIN <--> WEB["Live Web Search + Doc Fetch"]
    BRAIN <--> SDK["Sandboxed skydive SDK"]
    BRAIN <--> SKILLS["Compiled Skills (0 tokens) + Automations"]
    BRAIN <--> MCP["MCP Client / Server Bridge"]
    SDK --> GUARD["Capability Guard + Pre-Flight Sim"]
    SKILLS --> GUARD
    GUARD --> CORE
    KILL["Kill Switch Thread (Ctrl+Shift+X / 2x Esc)"] -. "halt + release all" .-> CORE
    YIELD["Human-First Yield"] -. "auto-pause" .-> CORE
```

---

## Quickstart

### Python + Rust Core

```powershell
uv venv .venv
uv pip install --python .venv\Scripts\python.exe maturin pytest pytest-asyncio keyring websockets pillow numpy
.venv\Scripts\maturin.exe develop --release --manifest-path open_skydive_core\Cargo.toml

# Preflight checks (no API keys required)
.venv\Scripts\python.exe -m open_skydive doctor-v2
.venv\Scripts\pytest.exe -q
```

### Tauri v2 Studio UI

```powershell
Set-Location studio
npm install
npm run dev      # Browser preview at http://localhost:1420/
npm run build    # TypeScript check + production Vite bundle
```

### Useful CLI Commands

```powershell
& ".\run.ps1" doctor-v2                    # v2 core, DPI V2, skills dir, boolean key presence
& ".\run.ps1" doctor --provider mock       # Full hardware + audio + kill-switch preflight
& ".\run.ps1" mcp-server                   # Safe stdio MCP server (dry_run=True default)
& ".\run.ps1" --provider groq              # Hybrid Groq 120B + Whisper + lazy local eye
& ".\run.ps1" --provider free_combo        # Groq Whisper + OpenRouter :free vision
& ".\run.ps1" --soak-seconds 30            # Fixed-buffer capture memory soak test
```

> If your Windows workspace path contains non-ASCII characters and you compile with MinGW, set `CARGO_TARGET_DIR` to an ASCII path (for example `$env:CARGO_TARGET_DIR="$env:LOCALAPPDATA\open-skydive-target"`).

---

## Architecture Overview

| Layer | Key Modules | Purpose |
| --- | --- | --- |
| **Rust Core** (`open_skydive_core/src/`) | `capture.rs`, `events.rs`, `uia.rs`, `uia_diff.rs`, `motion_vm.rs`, `windows_mgr.rs`, `input.rs`, `killswitch.rs` | Ping-pong DXGI capture, `SetWinEventHook` push events, differential UIA graph, Motion VM, DPI-aware input, Human-First Yield, OS-thread kill switch |
| **Tools & Planning** (`open_skydive/`) | `native_tools.py`, `router.py`, `capabilities.py`, `simulator.py`, `web_research.py`, `sdk.py` | 15 canonical tool schemas (OpenAI/Groq/Anthropic/Gemini), smart model routing, AST capability guard, pre-flight simulator, SSRF-guarded web research, sandboxed `skydive` SDK |
| **Skills & Memory** (`open_skydive/`) | `skills.py`, `automations.py`, `ledger.py`, `context_graph.py` | Watch-Once recording, multi-anchor self-healing selectors, 0-token replay, OS-event automations daemon, redacted undo journal, cross-app context graph |
| **Ecosystem & Diagnostics** (`open_skydive/`) | `mcp_bridge.py`, `benchmarks.py`, `audio_calibration.py`, `vision_hud.py`, `v2_doctor.py` | Bidirectional JSON-RPC 2.0 MCP bridge, metadata-only benchmark harness, auto-calibrated VAD noise floor, Set-of-Marks HUD frames, preflight doctor |
| **Studio UI** (`studio/`) | `src/views/*`, `src/components/*`, `src-tauri/src/main.rs` | Tauri v2 shell sharing Rust core modules directly, `WDA_EXCLUDEFROMCAPTURE` enforced before window show, WebGL orb/title/warp-field shaders, Credential Manager IPC |

---

## Providers

| Provider | Credentials | Voice Input | Screen Vision | Best For |
| --- | --- | --- | --- | --- |
| `groq` *(hybrid)* | `groq` | `whisper-large-v3-turbo` | Lazy `Qwen3-VL-2B` local eye | Fast multi-step planning and zero-billing voice |
| `local_vlm` | None (offline) | CPU `faster-whisper` (`tiny.en`) | In-process `Qwen3-VL-2B` INT4 | Offline desktop tasks on a 4 GB GPU |
| `free_combo` | `openrouter` (+ optional `groq`) | Groq Whisper or CPU Whisper | OpenRouter `:free` with fallback | Free-tier cloud vision |
| `openai` | `openai` | CPU Whisper | `gpt-4o-mini` (or compatible URL) | Reliable vision and native tool calling |
| `anthropic` | `anthropic` | CPU Whisper | `claude-sonnet-4-20250514` | Complex multi-step visual reasoning |
| `gemini` | `gemini` | Live bidirectional PCM | `gemini-live-1` / `duplex` | Continuous streaming and escalation |
| `mock` | None | Simulated | Simulated | Offline verification and CI |

API keys are saved solely in Windows Credential Manager under service `"open-skydive"` (never in `.env` files or `config.toml`).

---

## Safety Guarantees

- **Zero secrets on disk:** All credentials live in Windows Credential Manager. `SecretRedactor` scrubs active keys and common key shapes (`AIza`, `AQ.`, `sk-`, `gsk_`, `hf_`) across logs, traces, context graph entries, undo snapshots, MCP responses, and benchmark exports.
- **Excluded from capture:** Studio windows and dry-run overlays call `SetWindowDisplayAffinity(hwnd, WDA_EXCLUDEFROMCAPTURE)` before displaying.
- **Per-monitor DPI V2:** Enabled before querying monitor bounds, UIA coordinates, or injecting input.
- **Instant hardware-thread kill switch:** **`Ctrl+Shift+X`** and **double-tap `Esc`** flip `ABORTED` (`< 1 ms`), halt the Motion VM mid-stroke, and release held keys **and** mouse buttons.
- **Capability-scoped execution:** Every canonical tool, compiled skill, MCP call, and SDK script declares minimum capabilities (`ui_read`, `mouse`, `keyboard`, `motion_vm`, `window`, `clipboard`, `app_launch`, `net`, `shell`, `python_sdk`) before dispatch.
- **Dry-run default:** No live clicks, strokes, keystrokes, or shell commands fire until explicitly toggled off.
- **Zero `.unwrap()` / `.expect()`** across all native Rust runtime paths.

---

## Verification

- Test suite: `87` passing Python tests (covering v1 compatibility plus v2 Rust core, Phase 3 tools/SDK, Phase 4 skills/automations/undo/context graph, and Phase 5 MCP/benchmarks/VAD/HUD/doctor).
- Studio production build: TypeScript strict check + code-split Vite bundle (`three`, `motion`, `vendor` chunks).
- Tauri v2 backend: `cargo check` passes cleanly sharing the native Rust modules with zero PyO3 dependency.
- Note: Full bundled Tauri installer packaging (`tauri build`) and live Python-to-Tauri IPC wiring for Phase 3-5 modules are tracked as next release milestones; the Tauri shell currently binds native Rust OS primitives directly while Python Phase 3-5 runs via CLI/Python API.

---

## Documentation

- [SECURITY.md](SECURITY.md) — threat model, capability permissions, prompt-injection defenses, and sandbox guidance
- [CONTRIBUTING.md](CONTRIBUTING.md) — local setup, verification checks, and metadata-only latency benchmarks
- [LICENSE](LICENSE) — Apache-2.0 *(optional `OmniParser-v2.0_icon_detect` weights are AGPL-3.0)*
