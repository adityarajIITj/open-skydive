# Contributing to `open-skydive`

## Local Setup
```powershell
uv venv .venv
uv pip install --python .venv\Scripts\python.exe -e ".[dev,audio]"
maturin develop --manifest-path open_skydive_core\Cargo.toml
pytest -v
```

Before committing, run:
```powershell
gitleaks detect --source .
```

## Coding Rules
- Never create `.env*` files, commit API keys, or add plaintext credentials to `config.toml`.
- Keep `dry_run = true` as the default.
- Rust changes under `open_skydive_core/`: run `cargo check` and `maturin develop`; **no `.unwrap()`** inside `RegisterHotKey` or `SendInput` paths.
- Keep `open_skydive/anchor_snap.py` stateless (single pass, `150 ms` timeout, `48 px` radius cap).

## Good First Issue / Help Wanted: Funded Live Latency Checklist
If you have a funded **Gemini Live** (`gemini-live-1` / `gemini-live-duplex-1`) or **OpenAI Realtime** key, please share **metadata-only** benchmark results (never screenshots, recordings, or API keys):

- [ ] Run `open-skydive doctor --probe-quota` and note provider/model status (`active` vs `limit: 0`)
- [ ] Run `open-skydive --soak-seconds 300` on a `100%`, `125%`, or `150%` scaled Windows 10/11 monitor
- [ ] Confirm `Ctrl+Shift+X` and double-tap `Esc` abort in `< 5 ms`
- [ ] Run a `dry_run = true` voice + screen session and paste metadata-only `trace_ring` summary:
  - `model`: (e.g., `gemini-live-1`, `gemini-live-duplex-1`)
  - `dpi_scale`: (e.g., `125%`)
  - `capture_ms`: min / avg / p95
  - `encode_ms`: min / avg / p95
  - `ws_rtt_ms`: min / avg / p95
  - `inject_ms`: min / avg / p95
  - `barge_in_flush_ms`: measured `< 20 ms`
  - `escalation_model`: (`gemini-4-neon` / `gemini-4-carbon` verified)
