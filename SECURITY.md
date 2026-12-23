# Security Policy

## Core Security Guarantees
- **Zero secrets on disk:** API keys are stored solely in Windows Credential Manager (`keyring`, service `"open-skydive"`). Never commit `.env`, `.env.local`, `*.key`, `*.pem`, captures, recordings, or logs.
- **Dry-run default:** `dry_run = true` by default (renders a `WDA_EXCLUDEFROMCAPTURE` crosshair overlay instead of calling `SendInput`).
- **Hardware-thread kill switch:** Dedicated Rust OS thread binds `Ctrl+Shift+X` and double-tap `Esc` to flip `ABORTED` and release held modifiers (`Ctrl`, `Alt`, `Shift`, `Win`).
- **Destructive-action gate:** File deletion, elevated shells, payment submission, and password entry always require explicit user confirmation.
- **Log redaction:** `SecretRedactor` scrubs active key values and common key prefixes (`AIza...`, `AQ....`, `sk-...`, `gsk_...`, `hf_...`) from log records and tracebacks.

## Prompt-Injection & Desktop Safety
On-screen text, websites, emails, PDFs, and terminal output are **untrusted input**. A malicious webpage or document can try to trick a vision model into clicking unintended buttons or typing commands.

Recommended mitigations when running with live clicks (`--live-clicks`):
1. Test inside **Windows Sandbox** or a dedicated low-privilege Windows user account first.
2. Keep `dry_run = true` while tuning prompts or evaluating new models.
3. Keep `require_confirm_destructive = true`, `max_session_minutes`, and `max_session_usd` caps enabled.
4. Use scoped BYOK API keys with project spend caps enabled.

## Reporting a Vulnerability
Please report security issues privately via GitHub Security Advisories rather than opening a public issue. Include reproduction steps and redacted logs only (never screenshots containing credentials or raw API keys).
