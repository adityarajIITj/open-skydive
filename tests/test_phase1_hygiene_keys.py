"""Phase 1 acceptance tests: hygiene files, non-secret config, keyring storage & log redaction."""

from __future__ import annotations

import logging
from pathlib import Path

import pytest

from open_skydive.config import load_config_from_dict
from open_skydive.keys import (
    CI_ENV_OVERRIDE_VAR,
    KEYRING_SERVICE,
    REDACTED,
    clear_redaction_registry,
    delete_api_key,
    get_api_key,
    install_log_redactor,
    redact_text,
    set_api_key,
)

REPO_ROOT = Path(__file__).resolve().parent.parent


class InMemoryKeyring:
    def __init__(self) -> None:
        self.store: dict[tuple[str, str], str] = {}

    def set_password(self, service: str, username: str, password: str) -> None:
        self.store[(service, username)] = password

    def get_password(self, service: str, username: str) -> str | None:
        return self.store.get((service, username))

    def delete_password(self, service: str, username: str) -> None:
        self.store.pop((service, username), None)


@pytest.fixture(autouse=True)
def _clean_redaction_registry():
    clear_redaction_registry()
    yield
    clear_redaction_registry()


def test_hygiene_files_present() -> None:
    gitignore = (REPO_ROOT / ".gitignore").read_text(encoding="utf-8")
    for pattern in (".env", "*.key", "*.pem", "captures/", "recordings/", "logs/"):
        assert pattern in gitignore

    precommit = (REPO_ROOT / ".pre-commit-config.yaml").read_text(encoding="utf-8")
    assert "gitleaks" in precommit


def test_config_defaults_and_secret_rejection() -> None:
    cfg = load_config_from_dict({})
    assert cfg.safety.dry_run is True
    assert cfg.models.live_model == "gemini-live-1"
    assert cfg.models.escalation_model == "gemini-4-neon"
    assert cfg.stream.width == 1280
    assert cfg.stream.height == 720
    assert cfg.stream.jpeg_quality == 72
    assert cfg.audio.sample_rate_hz == 16000
    assert cfg.audio.chunk_bytes == 640
    assert cfg.grounding.max_snap_px == 48
    assert cfg.grounding.min_confidence == 0.55
    assert cfg.grounding.timeout_ms == 150

    with pytest.raises(ValueError, match="forbidden"):
        load_config_from_dict({"models": {"api_key": "never-put-secrets-here"}})


def test_key_save_writes_zero_files_to_disk(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    kr = InMemoryKeyring()
    secret = "AIza" + "SyTEST_FAKE_KEY_FOR_UNIT_TEST_123456"

    set_api_key("gemini", secret, keyring_backend=kr)
    assert kr.store[(KEYRING_SERVICE, "gemini-api-key")] == secret
    assert get_api_key("gemini", keyring_backend=kr, allow_ci_env=False) == secret
    # Zero files created on disk
    assert list(tmp_path.rglob("*")) == []

    delete_api_key("gemini", keyring_backend=kr)
    assert get_api_key("gemini", keyring_backend=kr, allow_ci_env=False) is None
    assert list(tmp_path.rglob("*")) == []


def test_ci_env_override_only_when_allowed(monkeypatch: pytest.MonkeyPatch) -> None:
    kr = InMemoryKeyring()
    fake = "test-ci-override-secret-value-999999"
    monkeypatch.setenv(CI_ENV_OVERRIDE_VAR, fake)
    assert get_api_key("gemini", keyring_backend=kr, allow_ci_env=False) is None
    assert get_api_key("gemini", keyring_backend=kr, allow_ci_env=True) == fake


def test_log_redactor_scrubs_active_secret_and_exceptions() -> None:
    kr = InMemoryKeyring()
    secret = "custom-runtime-token-ABCDE123456789"
    set_api_key("gemini", secret, keyring_backend=kr)

    records: list[str] = []

    class CaptureHandler(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            records.append(self.format(record))

    logger = logging.getLogger("open_skydive.test_redaction")
    logger.setLevel(logging.DEBUG)
    logger.handlers.clear()
    handler = CaptureHandler()
    logger.addHandler(handler)
    install_log_redactor(logger)

    logger.info("Connecting with key=%s", secret)
    try:
        raise RuntimeError(f"Auth error for token={secret}")
    except RuntimeError:
        logger.exception("Request failed")

    joined = "\n".join(records)
    assert secret not in joined
    assert REDACTED in joined
    assert redact_text("leak " + "AIza" + "Sy1234567890abcdefghijklmnop") == f"leak {REDACTED}"
