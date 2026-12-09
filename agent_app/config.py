"""Settings persistence and Windows DPAPI credential storage."""

from __future__ import annotations

import json
import math
import os
import sys
import tempfile
import urllib.parse
from collections.abc import Callable
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

from .errors import InputError, PolicyError
from .models import (
    DEEPSEEK_BASE_URL,
    OLLAMA_DUMMY_KEY,
    PROVIDER_PRESETS,
    VALID_PROVIDERS,
    VALID_TARGET_MODES,
    Settings,
)

APP_DIR_NAME = "ArchitectureCodeAgent"
SETTINGS_FILENAME = "config.json"
KEY_FILENAME = "key.dpapi"
API_KEY_ENV_VAR = "DEEPSEEK_API_KEY"
OPENROUTER_KEY_ENV_VAR = "OPENROUTER_API_KEY"
GENERIC_KEY_ENV_VAR = "AGENT_API_KEY"
PROVIDER_ENV_VAR = "AGENT_PROVIDER"
BASE_URL_ENV_VAR = "AGENT_BASE_URL"
LOOP_CAP_SCALE_ENV_VAR = "AGENT_LOOP_CAP_SCALE"
TARGET_MODE_ENV_VAR = "AGENT_TARGET_MODE"
REQUIRED_MODEL = "deepseek-v4-pro"
DPAPI_DESCRIPTION = "ArchitectureCodeAgent-API-Key"
_LOCAL_HTTP_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})

ProtectFn = Callable[[bytes], bytes]
UnprotectFn = Callable[[bytes], bytes]


def _default_dpapi_protect(data: bytes) -> bytes:
    if sys.platform != "win32":
        raise PolicyError(
            "CREDENTIAL_STORE_UNAVAILABLE",
            "Secure credential persistence requires Windows DPAPI.",
        )
    try:
        import win32crypt  # type: ignore[import-untyped]
    except ImportError as exc:
        raise PolicyError(
            "CREDENTIAL_STORE_UNAVAILABLE",
            "pywin32 (win32crypt) is unavailable for DPAPI protection.",
        ) from exc
    try:
        return win32crypt.CryptProtectData(data, DPAPI_DESCRIPTION, None, None, None, 0)
    except Exception as exc:
        raise PolicyError(
            "CREDENTIAL_STORE_FAILED",
            "Failed to encrypt API key with Windows DPAPI.",
        ) from exc


def _default_dpapi_unprotect(blob: bytes) -> bytes:
    if sys.platform != "win32":
        raise PolicyError(
            "CREDENTIAL_STORE_UNAVAILABLE",
            "Secure credential persistence requires Windows DPAPI.",
        )
    try:
        import win32crypt  # type: ignore[import-untyped]
    except ImportError as exc:
        raise PolicyError(
            "CREDENTIAL_STORE_UNAVAILABLE",
            "pywin32 (win32crypt) is unavailable for DPAPI decryption.",
        ) from exc
    try:
        _desc, plain = win32crypt.CryptUnprotectData(blob, None, None, None, 0)
        return bytes(plain)
    except Exception as exc:
        raise PolicyError(
            "CREDENTIAL_CORRUPT",
            "Saved DPAPI credential could not be decrypted for this Windows account.",
        ) from exc


def config_dir(base_dir: Path | None = None) -> Path:
    """Return per-user configuration directory (%APPDATA%/ArchitectureCodeAgent on Windows)."""
    if base_dir is not None:
        return base_dir
    if sys.platform == "win32":
        appdata = os.environ.get("APPDATA")
        root = Path(appdata) if appdata else (Path.home() / "AppData" / "Roaming")
    else:
        xdg = os.environ.get("XDG_CONFIG_HOME")
        root = Path(xdg) if xdg else (Path.home() / ".config")
    return root / APP_DIR_NAME


_CONFIG_WARNINGS: list[str] = []


def _record_warning(msg: str) -> None:
    _CONFIG_WARNINGS.append(msg)
    try:
        print(msg, file=sys.stderr)
    except Exception:
        pass


def pop_config_warnings() -> list[str]:
    """Return and clear buffered one-line warnings from load_settings / load_key."""
    out = list(_CONFIG_WARNINGS)
    _CONFIG_WARNINGS.clear()
    return out


def _atomic_write_bytes(path: Path, data: bytes, *, private: bool = False) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(tmp_path, 0o600 if private else 0o644)
        os.replace(tmp_path, path)
    except Exception:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def preset_base_url(provider: str) -> str:
    """Return preset base URL for a known provider (empty string for custom)."""
    if provider not in VALID_PROVIDERS:
        raise InputError(
            "SETTINGS_INVALID",
            f"Unknown provider {provider!r}; expected one of {', '.join(VALID_PROVIDERS)}.",
        )
    return PROVIDER_PRESETS[provider]


def validate_base_url(base_url: str) -> str:
    """Validate provider base URL: https:// anywhere, or http:// strictly for localhost."""
    if not isinstance(base_url, str) or not base_url.strip():
        raise InputError("SETTINGS_INVALID", "Base URL is required and cannot be empty.")
    cleaned = base_url.strip()
    if len(cleaned) > 512 or any(ord(c) <= 32 for c in cleaned):
        raise InputError(
            "SETTINGS_INVALID", "Base URL contains whitespace, control chars, or is too long."
        )
    try:
        parsed = urllib.parse.urlsplit(cleaned)
        scheme = parsed.scheme.lower()
        host = (parsed.hostname or "").lower()
        port = parsed.port
    except ValueError as exc:
        raise InputError("SETTINGS_INVALID", f"Invalid base URL: {exc}") from exc

    if scheme not in {"http", "https"}:
        raise InputError(
            "SETTINGS_INVALID",
            f"Unsupported base URL scheme {parsed.scheme!r}; "
            "use https:// (or http:// for localhost only).",
        )
    if not host:
        raise InputError("SETTINGS_INVALID", "Base URL must specify a valid host.")
    if port is not None and not (1 <= port <= 65535):
        raise InputError("SETTINGS_INVALID", "Base URL port must be between 1 and 65535.")
    if parsed.username or parsed.password:
        raise InputError("SETTINGS_INVALID", "Base URL must not contain embedded credentials.")
    if scheme == "http" and host not in _LOCAL_HTTP_HOSTS:
        raise InputError(
            "SETTINGS_INVALID",
            "Plain http:// base URLs are allowed only for localhost, "
            f"127.0.0.1, or ::1 (got {host!r}).",
        )
    return cleaned


def is_official_submission_run(settings: Settings) -> bool:
    """Return True iff using official DeepSeek provider, URL, deepseek-v4-pro, and scale 1.0."""
    return (
        settings.provider == "deepseek"
        and settings.model.strip() == REQUIRED_MODEL
        and settings.base_url.strip().rstrip("/") == DEEPSEEK_BASE_URL
        and settings.loop_cap_scale == 1.0
    )


def sanitize_base_url_for_log(base_url: str) -> str:
    """Strip any userinfo, query parameters, or fragments before logging a base URL."""
    cleaned = (base_url or "").strip()
    if not cleaned:
        return ""
    try:
        parsed = urllib.parse.urlsplit(cleaned)
        host = parsed.hostname or ""
        if ":" in host and not host.startswith("["):
            host = f"[{host}]"
        netloc = f"{host}:{parsed.port}" if parsed.port else host
        return urllib.parse.urlunsplit((parsed.scheme, netloc, parsed.path, "", ""))
    except Exception:
        return cleaned


def format_terminal_status(
    status_value: str,
    provider: str,
    model: str,
    *,
    official: bool,
) -> str:
    """Format terminal status with testing-mode label when not an official submission run."""
    if official:
        return status_value
    return f"{status_value} (testing mode: {provider} / {model})"


def validate_settings(settings: Settings) -> None:
    """Validate Settings bounds; raise InputError on invalid values."""
    if not isinstance(settings.provider, str) or settings.provider not in VALID_PROVIDERS:
        raise InputError(
            "SETTINGS_INVALID",
            f"Provider must be one of {', '.join(VALID_PROVIDERS)}.",
        )
    validate_base_url(settings.base_url)
    if (
        settings.provider == "deepseek"
        and settings.base_url.strip().rstrip("/") != DEEPSEEK_BASE_URL
    ):
        raise InputError(
            "SETTINGS_INVALID",
            "Provider 'deepseek' must use the official base URL https://api.deepseek.com. "
            "Use provider 'custom' with AGENT_API_KEY to target another server.",
        )

    if not isinstance(settings.model, str) or not settings.model.strip():
        if settings.provider != "deepseek":
            raise InputError(
                "SETTINGS_INVALID",
                f"Model ID is required for provider '{settings.provider}' (no default model).",
            )
        raise InputError("SETTINGS_INVALID", "Model ID must be a non-empty string.")
    if len(settings.model.strip()) > 128 or any(ord(c) < 32 for c in settings.model):
        raise InputError("SETTINGS_INVALID", "Model ID contains invalid characters or length.")

    int_bounds = [
        ("max_calls", settings.max_calls, 1, 1000),
        ("max_tools", settings.max_tools, 1, 5000),
        ("max_seconds", settings.max_seconds, 10, 86400),
        ("max_tokens", settings.max_tokens, 1024, 20_000_000),
        ("context_tokens", settings.context_tokens, 4096, 1_000_000),
        ("output_tokens", settings.output_tokens, 512, 384_000),
    ]
    for name, val, low, high in int_bounds:
        if isinstance(val, bool) or not isinstance(val, int) or val < low or val > high:
            raise InputError(
                "SETTINGS_INVALID",
                f"{name} must be an integer between {low} and {high}.",
            )

    if settings.output_tokens >= settings.context_tokens:
        raise InputError(
            "SETTINGS_INVALID",
            "output_tokens must be strictly smaller than context_tokens.",
        )

    if not isinstance(settings.max_cost_usd, Decimal):
        raise InputError("SETTINGS_INVALID", "max_cost_usd must be a Decimal.")
    if not settings.max_cost_usd.is_finite():
        raise InputError("SETTINGS_INVALID", "max_cost_usd must be finite (no NaN/Infinity).")
    if settings.max_cost_usd <= Decimal("0") or settings.max_cost_usd > Decimal("1000"):
        raise InputError("SETTINGS_INVALID", "max_cost_usd must be in (0, 1000].")

    if isinstance(settings.loop_cap_scale, bool) or not isinstance(
        settings.loop_cap_scale, (int, float)
    ):
        raise InputError("SETTINGS_INVALID", "loop_cap_scale must be a number in [1, 10].")
    scale_f = float(settings.loop_cap_scale)
    if not math.isfinite(scale_f) or scale_f < 1.0 or scale_f > 10.0:
        raise InputError("SETTINGS_INVALID", "loop_cap_scale must be between 1.0 and 10.0.")

    if not isinstance(settings.target_mode, str) or settings.target_mode not in VALID_TARGET_MODES:
        raise InputError(
            "SETTINGS_INVALID",
            f"target_mode must be one of {', '.join(VALID_TARGET_MODES)}.",
        )


def _settings_to_dict(settings: Settings) -> dict[str, Any]:
    return {
        "schema_version": "1.2",
        "provider": settings.provider,
        "base_url": settings.base_url.strip(),
        "model": settings.model.strip(),
        "max_calls": settings.max_calls,
        "max_tools": settings.max_tools,
        "max_seconds": settings.max_seconds,
        "max_tokens": settings.max_tokens,
        "max_cost_usd": str(settings.max_cost_usd),
        "context_tokens": settings.context_tokens,
        "output_tokens": settings.output_tokens,
        "loop_cap_scale": float(settings.loop_cap_scale),
        "target_mode": settings.target_mode,
    }


def _settings_from_dict(raw: dict[str, Any]) -> Settings:
    defaults = Settings()
    cost_raw = raw.get("max_cost_usd", str(defaults.max_cost_usd))
    if isinstance(cost_raw, bool) or not isinstance(cost_raw, (str, int, float)):
        raise InputError("SETTINGS_INVALID", "Invalid max_cost_usd value.")
    try:
        cost = Decimal(str(cost_raw))
    except InvalidOperation as exc:
        raise InputError("SETTINGS_INVALID", "Invalid Decimal for max_cost_usd.") from exc

    provider = raw.get("provider", "deepseek")
    if not isinstance(provider, str) or provider not in VALID_PROVIDERS:
        raise InputError("SETTINGS_INVALID", "Invalid provider in config.json.")
    default_url = PROVIDER_PRESETS[provider]
    default_model = REQUIRED_MODEL if provider == "deepseek" else ""
    default_scale = 1.0 if provider == "deepseek" else 3.0
    scale_raw = raw.get("loop_cap_scale", default_scale)
    if isinstance(scale_raw, bool) or not isinstance(scale_raw, (int, float)):
        raise InputError("SETTINGS_INVALID", "Invalid loop_cap_scale in config.json.")

    target_raw = raw.get("target_mode", "desktop")
    if not isinstance(target_raw, str) or target_raw not in VALID_TARGET_MODES:
        raise InputError("SETTINGS_INVALID", "Invalid target_mode in config.json.")

    parsed = Settings(
        provider=provider,
        base_url=raw.get("base_url", default_url),
        model=raw.get("model", default_model),
        max_calls=raw.get("max_calls", defaults.max_calls),
        max_tools=raw.get("max_tools", defaults.max_tools),
        max_seconds=raw.get("max_seconds", defaults.max_seconds),
        max_tokens=raw.get("max_tokens", defaults.max_tokens),
        max_cost_usd=cost,
        context_tokens=raw.get("context_tokens", defaults.context_tokens),
        output_tokens=raw.get("output_tokens", defaults.output_tokens),
        loop_cap_scale=float(scale_raw),
        target_mode=target_raw,
    )
    validate_settings(parsed)
    return parsed


def load_settings(*, base_dir: Path | None = None) -> Settings:
    """Load settings from config.json; return safe defaults with warning if corrupt."""
    path = config_dir(base_dir) / SETTINGS_FILENAME
    if not path.exists():
        return Settings()
    try:
        raw_text = path.read_text(encoding="utf-8")
        data = json.loads(raw_text)
        if not isinstance(data, dict):
            _record_warning(
                "Warning: config.json root is not an object; reset to default settings."
            )
            return Settings()
        return _settings_from_dict(data)
    except Exception as exc:
        _record_warning(
            f"Warning: config.json invalid ({type(exc).__name__}); using default settings."
        )
        return Settings()


def save_settings(settings: Settings, *, base_dir: Path | None = None) -> None:
    """Validate and atomically write settings to config.json."""
    validate_settings(settings)
    path = config_dir(base_dir) / SETTINGS_FILENAME
    payload = json.dumps(_settings_to_dict(settings), indent=2, sort_keys=True) + "\n"
    _atomic_write_bytes(path, payload.encode("utf-8"))


def _key_file_path(base_dir: Path | None, provider: str) -> Path:
    if provider not in VALID_PROVIDERS:
        raise InputError("SETTINGS_INVALID", f"Unknown provider {provider!r}.")
    fname = KEY_FILENAME if provider == "deepseek" else f"key_{provider}.dpapi"
    return config_dir(base_dir) / fname


def save_key(
    key: str,
    *,
    provider: str = "deepseek",
    base_dir: Path | None = None,
    protect_fn: ProtectFn | None = None,
) -> None:
    """Protect and store API key per provider via Windows DPAPI; never falls back to plaintext."""
    cleaned = key.strip() if isinstance(key, str) else ""
    if not cleaned:
        raise InputError("AUTH_MISSING", "API key must be non-empty.")
    if any(ord(c) < 32 for c in cleaned):
        raise InputError("AUTH_INVALID", "API key contains control characters.")

    path = _key_file_path(base_dir, provider)
    protector = protect_fn or _default_dpapi_protect
    blob = protector(cleaned.encode("utf-8"))
    if not isinstance(blob, (bytes, bytearray)) or bytes(blob) == cleaned.encode("utf-8"):
        raise PolicyError("CREDENTIAL_STORE_FAILED", "Credential protector did not encrypt key.")

    _atomic_write_bytes(path, bytes(blob), private=True)


def load_key(
    *,
    provider: str = "deepseek",
    base_dir: Path | None = None,
    unprotect_fn: UnprotectFn | None = None,
) -> str | None:
    """Load DPAPI-protected API key for provider; warns and returns None if corrupt."""
    path = _key_file_path(base_dir, provider)
    if not path.exists():
        return None
    try:
        blob = path.read_bytes()
        if not blob:
            _record_warning(f"Warning: saved {path.name} is empty; please re-enter your API key.")
            return None
        unprotector = unprotect_fn or _default_dpapi_unprotect
        plain = unprotector(blob).decode("utf-8").strip()
        if not plain:
            _record_warning(f"Warning: saved {path.name} was blank; please re-enter your API key.")
            return None
        return plain
    except Exception as exc:
        _record_warning(
            f"Warning: saved API key could not be decrypted ({type(exc).__name__}); "
            "please re-enter your API key."
        )
        return None


def delete_key(*, provider: str = "deepseek", base_dir: Path | None = None) -> None:
    """Delete saved encrypted credential blob for provider if it exists."""
    path = _key_file_path(base_dir, provider)
    path.unlink(missing_ok=True)


def _env_key_for_provider(provider: str) -> str:
    if provider == "deepseek":
        return os.environ.get(API_KEY_ENV_VAR, "").strip()
    if provider == "openrouter":
        return (
            os.environ.get(OPENROUTER_KEY_ENV_VAR, "").strip()
            or os.environ.get(GENERIC_KEY_ENV_VAR, "").strip()
        )
    return os.environ.get(GENERIC_KEY_ENV_VAR, "").strip()


def resolve_key(
    explicit: str | None = None,
    *,
    provider: str = "deepseek",
    base_dir: Path | None = None,
    unprotect_fn: UnprotectFn | None = None,
) -> str:
    """Resolve API key per provider: explicit > provider env > DPAPI store (> dummy for ollama)."""
    if provider not in VALID_PROVIDERS:
        raise InputError("SETTINGS_INVALID", f"Unknown provider {provider!r}.")
    if isinstance(explicit, str) and explicit.strip():
        return explicit.strip()

    env_val = _env_key_for_provider(provider)
    if env_val:
        return env_val

    stored = load_key(provider=provider, base_dir=base_dir, unprotect_fn=unprotect_fn)
    if stored:
        return stored

    if provider == "ollama":
        return OLLAMA_DUMMY_KEY

    env_hint = (
        API_KEY_ENV_VAR
        if provider == "deepseek"
        else (OPENROUTER_KEY_ENV_VAR if provider == "openrouter" else GENERIC_KEY_ENV_VAR)
    )
    raise InputError(
        "AUTH_MISSING",
        f"API key required for provider '{provider}'. "
        f"Set it in the UI, {env_hint}, or DPAPI store.",
    )
