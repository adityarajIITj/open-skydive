# Contributing to `open-skydive`

## Local Setup

```powershell
# Python + Rust native extension
uv venv .venv
uv pip install --python .venv\Scripts\python.exe maturin pytest pytest-asyncio keyring websockets pillow numpy
.venv\Scripts\maturin.exe develop --release --manifest-path open_skydive_core\Cargo.toml
.venv\Scripts\pytest.exe -q
.venv\Scripts\python.exe -m open_skydive doctor-v2

# Tauri v2 Studio UI
Set-Location studio
npm ci
npm run build
```

Before committing, verify zero leaked secrets:

```powershell
gitleaks detect --source .
```

## Coding Rules
- Never create `.env*` files, commit API keys, or store plaintext credentials in `config.toml` or skill packs.
- Keep `dry_run = true` as the default across new tools, skills, automations, and MCP handlers.
- Every new canonical tool in `open_skydive/native_tools.py` must declare required capabilities in `open_skydive/capabilities.py` (enforced by tests).
- Rust code under `open_skydive_core/src/*.rs` and `studio/src-tauri/src/*.rs`: **zero `.unwrap()` / `.expect()`**; run `cargo check` and `cargo test` after edits.
- Keep `open_skydive/anchor_snap.py` stateless (single pass, `150 ms` timeout, `48 px` radius cap).
- All user-visible windows and overlays must apply `WDA_EXCLUDEFROMCAPTURE` before showing.

## Good First Issue / Help Wanted: Funded Live Latency Checklist
If you have a funded **Gemini Live** (`gemini-live-1` / `gemini-live-duplex-1`) or **OpenAI Realtime** key, share **metadata-only** benchmark results (never screenshots, recordings, or API keys):

- [ ] Run `open-skydive doctor --probe-quota` and note provider/model status (`active` vs `limit: 0`)
- [ ] Run `open-skydive doctor-v2` and verify `dpi_v2: true` and `rust_exports_ok: true`
- [ ] Run `open-skydive --soak-seconds 300` on a `100%`, `125%`, or `150%` scaled Windows 10/11 monitor
- [ ] Confirm `Ctrl+Shift+X` and double-tap `Esc` abort mid-stroke in `< 5 ms`
- [ ] Paste a redacted metadata-only `trace_ring` or `benchmarks.py` leaderboard summary (`capture_ms`, `encode_ms`, `ws_rtt_ms`, `inject_ms`, `barge_in_flush_ms`)
