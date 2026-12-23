"""Windows Credential Manager (keyring) storage and log secret redaction.

Hard Condition #1: Zero secrets on disk.
- Never writes .env, JSON keys, or plaintext credential files.
- Uses keyring service "open-skydive" (Windows Credential Manager on Windows).
- Optional in-memory env var override only for CI tests.
- Redacts all active secret values in every registered log handler.
"""

from __future__ import annotations

import logging
import os
import re
import threading
from typing import Iterable

KEYRING_SERVICE = "open-skydive"
CI_ENV_OVERRIDE_VAR = "OPEN_SKYDIVE_CI_TEST_API_KEY"
REDACTED = "[REDACTED]"

# Patterns for common API key shapes as defense-in-depth alongside exact-value redaction.
_KEY_PATTERNS = (
    re.compile(r"AIza[0-9A-Za-z_\-]{20,}"),
    re.compile(r"AQ\.[0-9A-Za-z_\-]{20,}"),
    re.compile(r"sk-[0-9A-Za-z_\-]{20,}"),
    re.compile(r"gsk_[0-9A-Za-z]{20,}"),
    re.compile(r"hf_[0-9A-Za-z]{20,}"),
)

_registry_lock = threading.Lock()
_active_secrets: set[str] = set()


class SecretMissingError(RuntimeError):
    """Raised when no BYOK API key is configured in Credential Manager."""


def register_secret_for_redaction(secret: str | None) -> None:
    """Track an active secret value in memory so log handlers redact it."""
    if not secret:
        return
    with _registry_lock:
        _active_secrets.add(secret)


def unregister_secret_for_redaction(secret: str | None) -> None:
    """Remove a secret from the in-memory redaction registry."""
    if not secret:
        return
    with _registry_lock:
        _active_secrets.discard(secret)


def clear_redaction_registry() -> None:
    """Clear tracked secrets (intended for unit tests)."""
    with _registry_lock:
        _active_secrets.clear()


def _snapshot_secrets() -> tuple[str, ...]:
    with _registry_lock:
        # Longest-first avoids partial-prefix leaks when one key is a substring of another.
        return tuple(sorted(_active_secrets, key=len, reverse=True))


def redact_text(text: str, extra_secrets: Iterable[str] = ()) -> str:
    """Replace active key values and known key patterns with [REDACTED]."""
    if not text:
        return text
    secrets = list(_snapshot_secrets())
    for s in extra_secrets:
        if s:
            secrets.append(s)
    # Deduplicate preserving longest-first order
    if extra_secrets:
        secrets = sorted(set(secrets), key=len, reverse=True)
    out = text
    for secret in secrets:
        if secret in out:
            out = out.replace(secret, REDACTED)
    for pattern in _KEY_PATTERNS:
        out = pattern.sub(REDACTED, out)
    return out


class SecretRedactor(logging.Filter):
    """Logging filter that redacts all active BYOK key values from log records."""

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            rendered = record.getMessage()
            redacted = redact_text(rendered)
            if redacted != rendered:
                record.msg = redacted
                record.args = ()
            elif isinstance(record.msg, str):
                record.msg = redact_text(record.msg)
        except Exception:
            # Fail closed: never emit a raw message if formatting threw with secret args.
            record.msg = REDACTED
            record.args = ()

        if record.exc_info and record.exc_info[1] is not None:
            exc_type, exc_val, exc_tb = record.exc_info
            # Preserve original exception type name but scrub message via exc_text.
            formatter = logging.Formatter()
            record.exc_text = redact_text(formatter.formatException((exc_type, exc_val, exc_tb)))
            record.exc_info = None
        elif record.exc_text:
            record.exc_text = redact_text(record.exc_text)

        if record.stack_info:
            record.stack_info = redact_text(record.stack_info)

        return True


def install_log_redactor(logger: logging.Logger | None = None) -> SecretRedactor:
    """Attach a SecretRedactor filter to a logger and all of its handlers."""
    target = logger if logger is not None else logging.getLogger()
    redactor = SecretRedactor()

    if not any(isinstance(f, SecretRedactor) for f in target.filters):
        target.addFilter(redactor)
    for handler in target.handlers:
        if not any(isinstance(f, SecretRedactor) for f in handler.filters):
            handler.addFilter(redactor)
    return redactor


def _get_keyring():
    import keyring

    return keyring


def _ci_env_allowed() -> bool:
    return bool(os.environ.get("CI") or os.environ.get("PYTEST_CURRENT_TEST"))


def _account_name(provider: str) -> str:
    return f"{provider.strip().lower()}-api-key"


def set_api_key(provider: str, api_key: str, *, keyring_backend=None) -> None:
    """Store a BYOK API key solely in Windows Credential Manager (never on disk)."""
    cleaned = api_key.strip()
    if not cleaned:
        raise ValueError("API key must not be empty")
    kr = keyring_backend if keyring_backend is not None else _get_keyring()
    kr.set_password(KEYRING_SERVICE, _account_name(provider), cleaned)
    register_secret_for_redaction(cleaned)


def get_api_key(
    provider: str = "gemini",
    *,
    keyring_backend=None,
    allow_ci_env: bool | None = None,
) -> str | None:
    """Fetch a BYOK API key from Windows Credential Manager.

    An in-memory environment variable override (OPEN_SKYDIVE_CI_TEST_API_KEY) is
    honored strictly for CI/test runs and never persisted to disk.
    """
    use_ci = _ci_env_allowed() if allow_ci_env is None else allow_ci_env
    if use_ci:
        env_key = os.environ.get(CI_ENV_OVERRIDE_VAR, "").strip()
        if env_key:
            register_secret_for_redaction(env_key)
            return env_key

    kr = keyring_backend if keyring_backend is not None else _get_keyring()
    value = kr.get_password(KEYRING_SERVICE, _account_name(provider))
    if value:
        register_secret_for_redaction(value)
    return value


def require_api_key(provider: str = "gemini", **kwargs) -> str:
    """Return the active BYOK key or raise SecretMissingError."""
    key = get_api_key(provider, **kwargs)
    if not key:
        raise SecretMissingError(
            f"No API key found in Credential Manager (service={KEYRING_SERVICE!r}, "
            f"provider={provider!r}). Save one with open_skydive.keys.set_api_key()."
        )
    return key


def delete_api_key(provider: str = "gemini", *, keyring_backend=None) -> None:
    """Delete a stored BYOK key from Windows Credential Manager."""
    kr = keyring_backend if keyring_backend is not None else _get_keyring()
    account = _account_name(provider)
    existing = kr.get_password(KEYRING_SERVICE, account)
    try:
        kr.delete_password(KEYRING_SERVICE, account)
    except Exception:
        # Ignore missing-entry errors from platform keyring backends.
        pass
    if existing:
        unregister_secret_for_redaction(existing)
