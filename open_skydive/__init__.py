"""open-skydive v2: general-purpose zero-shot Windows desktop OS-agent runtime."""

from open_skydive.config import AppConfig, load_config
from open_skydive.keys import SecretRedactor, delete_api_key, get_api_key, install_log_redactor, set_api_key
from open_skydive.v2_doctor import run_v2_doctor

__version__ = "2.0.0a1"

__all__ = [
    "__version__",
    "AppConfig",
    "SecretRedactor",
    "delete_api_key",
    "get_api_key",
    "install_log_redactor",
    "load_config",
    "run_v2_doctor",
    "set_api_key",
]
