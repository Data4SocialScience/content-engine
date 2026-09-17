"""
orchestrator/provider_config.py
"""
import os
import re
from pathlib import Path

import yaml

_KNOWN_KEYS: dict[str, list[str]] = {
    "script_generation": ["api_key", "model_id", "provider"],
    "voice_synthesis": ["api_key", "model_id", "voice_id_override"],
    "avatar_render": ["api_key", "presenter_id", "base_url"],
    "caption_generation": ["api_key", "model_size", "device"],
    "qc_model_judge": ["api_key", "model_id"],
}

_PROJECT_ROOT = Path(__file__).resolve().parent.parent
_PLACEHOLDER_CREDENTIALS = {
    "API_KEY",
    "CHANGEME",
    "PLACEHOLDER",
    "REPLACE_ME",
    "YOUR_API_KEY_HERE",
    "YOUR_DID_API_KEY_HERE",
    "YOUR_ELEVENLABS_API_KEY_HERE",
    "YOUR_GEMINI_API_KEY_HERE",
    "YOUR_OPENAI_API_KEY_HERE",
}


class ProviderConfigurationError(ValueError):
    """Raised before provider construction when credentials are unusable."""


def _validate_api_key(capability: str, config: dict) -> None:
    if "api_key" not in config:
        return

    value = config["api_key"]
    raw = value.strip() if isinstance(value, str) else ""
    normalized = re.sub(r"[^A-Z0-9]+", "_", raw.upper()).strip("_")
    is_placeholder = (
        not raw
        or normalized in _PLACEHOLDER_CREDENTIALS
        or (
            normalized.startswith("YOUR_")
            and ("KEY" in normalized or "TOKEN" in normalized)
        )
        or raw.startswith("${")
        or (raw.startswith("<") and raw.endswith(">"))
        or re.fullmatch(r"[0xX]+", raw) is not None
    )
    if is_placeholder:
        raise ProviderConfigurationError(
            f"Invalid api_key for capability '{capability}': configured credentials "
            "must be a real non-placeholder value. Remove the setting to use the "
            "offline stub provider."
        )

def load_provider_config(capability: str) -> dict:
    config: dict = {}
    config_dir = Path(
        os.environ.get(
            "PROVIDER_CONFIG_DIR", _PROJECT_ROOT / "configs" / "providers"
        )
    )
    config_path = config_dir / f"{capability}.yaml"
    if config_path.exists():
        try:
            with open(config_path, encoding="utf-8") as f:
                loaded = yaml.safe_load(f)
        except yaml.YAMLError as exc:
            raise ProviderConfigurationError(
                f"Provider configuration {config_path} is not valid YAML: {exc}"
            ) from exc
        if loaded is not None and not isinstance(loaded, dict):
            raise ProviderConfigurationError(
                f"Provider configuration {config_path} must contain a YAML mapping."
            )
        config = loaded or {}

    prefix = capability.upper().replace("-", "_")
    keys_to_check = set(config.keys()) | set(_KNOWN_KEYS.get(capability, []))
    for key in keys_to_check:
        env_key = f"{prefix}_{key.upper()}"
        if env_key in os.environ:
            config[key] = os.environ[env_key]
    _validate_api_key(capability, config)
    return config
