"""Persistent application settings stored under ``OLLAMA_WEB_DATA_DIR``."""

from __future__ import annotations

import json
import math
import threading
from copy import deepcopy
from pathlib import Path
from typing import Any

from .context_budget import DEFAULT_TOOL_SETTINGS, validate_tool_settings
from .ollama_connection import normalize_endpoint

NUM_CTX_VALUES = (4096, 8192, 16384, 32768, 65536, 131072, 262144)
INTEGER_OPTIONS = {
    "num_ctx",
    "num_keep",
    "seed",
    "num_predict",
    "top_k",
    "repeat_last_n",
}
FLOAT_OPTIONS = {
    "temperature",
    "top_p",
    "min_p",
    "repeat_penalty",
    "presence_penalty",
    "frequency_penalty",
}
OPTION_KEYS = INTEGER_OPTIONS | FLOAT_OPTIONS | {"stop"}
REMOVED_OPTIONS = {"tfs_z", "mirostat", "mirostat_tau", "mirostat_eta", "typical_p"}
PROVIDERS = {
    "web_search_provider": ("ddgs", "ollama"),
    "web_fetch_provider": ("builtin", "ollama"),
}
SUPPORTED_LANGUAGES = {"ja", "en"}

_LOCK = threading.RLock()


class SettingsValidationError(ValueError):
    """Raised when persisted settings do not match the public schema."""


def default_app_settings(language: str = "ja") -> dict[str, Any]:
    """Return a fresh settings object with required slider defaults."""
    if language not in SUPPORTED_LANGUAGES:
        language = "ja"
    return {
        "ui": {"language": language},
        "tools": {**DEFAULT_TOOL_SETTINGS, **{key: values[0] for key, values in PROVIDERS.items()}},
        "ollama": {
            "endpoint": "",
            "system_prompt": "",
            "options": {"temperature": 0.8, "num_ctx": 8192},
        },
    }


def settings_file(data_dir: str | Path) -> Path:
    return Path(data_dir).resolve() / "settings.json"


def _require_keys(value: dict[str, Any], allowed: set[str], where: str) -> None:
    unknown = set(value) - allowed
    if unknown:
        raise SettingsValidationError(f"Unknown {where} field(s): {', '.join(sorted(unknown))}")


def _validate_options(raw: Any) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise SettingsValidationError("ollama.options must be an object")
    _require_keys(raw, OPTION_KEYS, "option")

    cleaned: dict[str, Any] = {}
    for key, value in raw.items():
        if key in INTEGER_OPTIONS:
            if isinstance(value, bool) or not isinstance(value, int):
                raise SettingsValidationError(f"ollama.options.{key} must be an integer")
            cleaned[key] = value
        elif key in FLOAT_OPTIONS:
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                raise SettingsValidationError(f"ollama.options.{key} must be a number")
            number = float(value)
            if not math.isfinite(number):
                raise SettingsValidationError(f"ollama.options.{key} must be finite")
            cleaned[key] = number
        elif key == "stop":
            if not isinstance(value, list) or not all(
                isinstance(item, str) and item for item in value
            ):
                raise SettingsValidationError(
                    "ollama.options.stop must be an array of non-empty strings"
                )
            cleaned[key] = list(value)

    if "temperature" not in cleaned or not 0 <= cleaned["temperature"] <= 2:
        raise SettingsValidationError("ollama.options.temperature must be between 0 and 2")
    if cleaned.get("num_ctx") not in NUM_CTX_VALUES:
        raise SettingsValidationError("ollama.options.num_ctx is not an allowed context size")
    return cleaned


def validate_app_settings(raw: Any, *, configured_host: str | None = None) -> dict[str, Any]:
    """Validate and normalize the settings API payload."""
    if not isinstance(raw, dict):
        raise SettingsValidationError("Settings must be an object")
    _require_keys(raw, {"ui", "ollama", "tools", "tool_budget"}, "settings")
    if not {"ui", "ollama"} <= set(raw):
        raise SettingsValidationError("Settings must contain ui and ollama")

    ui = raw["ui"]
    if not isinstance(ui, dict):
        raise SettingsValidationError("ui must be an object")
    _require_keys(ui, {"language"}, "ui")
    language = ui.get("language")
    if language not in SUPPORTED_LANGUAGES:
        raise SettingsValidationError("ui.language must be ja or en")

    ollama = raw["ollama"]
    if not isinstance(ollama, dict):
        raise SettingsValidationError("ollama must be an object")
    _require_keys(ollama, {"endpoint", "system_prompt", "options"}, "ollama")
    if not {"system_prompt", "options"} <= set(ollama):
        raise SettingsValidationError("ollama must contain system_prompt and options")
    system_prompt = ollama["system_prompt"]
    if not isinstance(system_prompt, str):
        raise SettingsValidationError("ollama.system_prompt must be a string")
    if len(system_prompt) > 20_000:
        raise SettingsValidationError("ollama.system_prompt is too long")

    tools = raw.get("tools")
    if tools is None and "tools" not in raw:
        tools = dict(DEFAULT_TOOL_SETTINGS)
        # Migrate the old response reserve into the single context-use ceiling.
        legacy = raw.get("tool_budget")
        reserve = legacy.get("response_reserve_ratio") if isinstance(legacy, dict) else None
        if (
            isinstance(reserve, (int, float))
            and not isinstance(reserve, bool)
            and math.isfinite(reserve)
            and 0 < reserve < 1
        ):
            tools["context_usage_limit"] = 1 - reserve
    if not isinstance(tools, dict):
        raise SettingsValidationError("tools must be an object")
    _require_keys(tools, set(DEFAULT_TOOL_SETTINGS) | set(PROVIDERS), "tools")
    try:
        cleaned_tools: dict[str, Any] = validate_tool_settings(
            {key: tools[key] for key in DEFAULT_TOOL_SETTINGS if key in tools}
        )
        for key, choices in PROVIDERS.items():
            provider = tools.get(key, choices[0])
            if provider not in choices:
                raise SettingsValidationError(f"Invalid {key}")
            cleaned_tools[key] = provider
        endpoint = normalize_endpoint(ollama.get("endpoint", ""), configured_host)
    except ValueError as exc:
        raise SettingsValidationError(str(exc)) from exc

    return {
        "ui": {"language": language},
        "tools": cleaned_tools,
        "ollama": {
            "endpoint": endpoint,
            "system_prompt": system_prompt,
            "options": _validate_options(ollama["options"]),
        },
    }


def load_app_settings(data_dir: str | Path, default_language: str = "ja") -> dict[str, Any]:
    """Load validated settings, falling back safely when absent or malformed."""
    default = default_app_settings(default_language)
    path = settings_file(data_dir)
    with _LOCK:
        if not path.exists():
            return default
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(raw, dict) and isinstance(ollama := raw.get("ollama"), dict):
                if isinstance(options := ollama.get("options"), dict):
                    ollama["options"] = {
                        key: value for key, value in options.items() if key not in REMOVED_OPTIONS
                    }
            return validate_app_settings(raw)
        except (OSError, json.JSONDecodeError, SettingsValidationError):
            return default


def save_app_settings(
    data_dir: str | Path, raw: Any, *, configured_host: str | None = None
) -> dict[str, Any]:
    """Validate and atomically persist settings, returning the normalized value."""
    cleaned = validate_app_settings(raw, configured_host=configured_host)
    path = settings_file(data_dir)
    temp_path = path.with_suffix(".json.tmp")
    with _LOCK:
        path.parent.mkdir(parents=True, exist_ok=True)
        temp_path.write_text(
            json.dumps(cleaned, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        temp_path.replace(path)
    return deepcopy(cleaned)
