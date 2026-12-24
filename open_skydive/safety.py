"""Destructive-action classification and confirmation gate."""

from __future__ import annotations

import re
from dataclasses import dataclass

_DESTRUCTIVE_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "file_delete",
        re.compile(
            r"\b(delete|remove|erase|trash|recycle|unlink|rm\s+-rf|del\s+/|format\s+[a-z]:|wipe)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "elevated_shell",
        re.compile(
            r"\b(run\s+as\s+administrator|elevated|uac|sudo|powershell.*-verb\s+runas|reg\s+delete|bcdedit)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "payment_submit",
        re.compile(
            r"\b(pay\s+now|place\s+order|complete\s+purchase|confirm\s+payment|submit\s+payment|checkout|transfer\s+funds|wire\s+transfer)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "password_entry",
        re.compile(
            r"\b(password|passphrase|pin\s+code|secret\s+key|cvv|ssn|two-factor|2fa\s+code|otp)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "destructive_hotkey",
        re.compile(
            r"\b(shift\+delete|shift\+del|ctrl\+alt\+delete|ctrl\+alt\+del)\b",
            re.IGNORECASE,
        ),
    ),
)


@dataclass(frozen=True, slots=True)
class SafetyCheckResult:
    destructive: bool
    category: str | None = None
    reason: str | None = None


def classify_action(
    *,
    label: str = "",
    action_type: str = "",
    text: str = "",
    window_title: str = "",
) -> SafetyCheckResult:
    """Detect actions that always require explicit user confirmation."""
    if action_type == "run_shell":
        return SafetyCheckResult(
            destructive=True,
            category="shell_command",
            reason="Arbitrary shell command always requires explicit user confirmation.",
        )
    haystack = " | ".join(part for part in (action_type, label, text, window_title) if part)
    for category, pattern in _DESTRUCTIVE_PATTERNS:
        match = pattern.search(haystack)
        if match:
            return SafetyCheckResult(
                destructive=True,
                category=category,
                reason=f"Matched {category} rule on {match.group(0)!r}",
            )
    return SafetyCheckResult(destructive=False)
