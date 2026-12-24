# Security Policy

## Core Security Guarantees
- **Zero secrets on disk:** API keys are stored solely in Windows Credential Manager (`keyring`, service `"open-skydive"`). Never commit `.env`, `.env.local`, `*.key`, `*.pem`, captures, recordings, or logs.
- **Dry-run default:** `dry_run = true` by default across the desktop loop, Motion VM, `skydive` SDK, compiled skills, automations daemon, undo ledger, and MCP server.
- **Excluded from capture:** The Tauri Studio window, dry-run crosshair, and Vision HUD frames enforce `SetWindowDisplayAffinity(hwnd, WDA_EXCLUDEFROMCAPTURE)` before showing.
- **Hardware-thread kill switch:** A dedicated Rust OS thread binds `Ctrl+Shift+X` and double-tap `Esc` to flip `ABORTED`, halt Motion VM strokes mid-flight, and release held modifiers **and** mouse buttons.
- **Capability-scoped execution:** Tools, compiled skills, SDK scripts, and MCP calls are gated by explicit `CapabilityGrant` permissions. The sandboxed `skydive` SDK performs static AST inspection and permits only `math` imports at runtime.
- **Log & output redaction:** `SecretRedactor` scrubs active keys and known key prefixes (`AIza...`, `AQ....`, `sk-...`, `gsk_...`, `hf_...`) across logs, tracebacks, context graph entries, undo snapshots, MCP responses, and benchmark exports.
- **SSRF guards:** `web_research` blocks non-HTTP(S) schemes, `localhost`, loopback, and private/link-local IP ranges before fetching pages.
- **Destructive-action gate:** File deletion, elevated shells, payment submission, and password entry always require explicit user confirmation.

## Prompt-Injection & Desktop Safety
On-screen text, websites, emails, PDFs, fetched docs, MCP responses, and terminal output are **untrusted input**. Malicious content can attempt to trick a model into invoking unintended tools.

Recommended mitigations when running with live clicks (`--live-clicks`):
1. Test inside **Windows Sandbox** or a dedicated low-privilege Windows account first.
2. Keep `dry_run = true` while evaluating new models, prompts, skills, or MCP servers.
3. Grant only the minimum required capabilities (`ui_read` + `net` for read-only MCP/research tasks).
4. Keep `require_confirm_destructive = true`, `max_session_minutes`, and `max_session_usd` caps enabled.
5. Use scoped BYOK API keys with provider spend caps enabled.

## Reporting a Vulnerability
Please report security issues privately via GitHub Security Advisories rather than opening a public issue. Include reproduction steps and redacted logs only (never screenshots containing credentials or raw API keys).
