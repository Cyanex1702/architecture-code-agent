"""Settings persistence and Windows DPAPI credential storage."""

from __future__ import annotations

import json
import os
import sys
import tempfile
from collections.abc import Callable
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

from .errors import InputError, PolicyError
from .models import Settings

APP_DIR_NAME = "ArchitectureCodeAgent"
SETTINGS_FILENAME = "config.json"
KEY_FILENAME = "key.dpapi"
API_KEY_ENV_VAR = "DEEPSEEK_API_KEY"
REQUIRED_MODEL = "deepseek-v4-pro"
DPAPI_DESCRIPTION = "ArchitectureCodeAgent-DeepSeek-API-Key"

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


def validate_settings(settings: Settings) -> None:
    """Validate Settings bounds; raise InputError on invalid values."""
    if not isinstance(settings.model, str) or not settings.model.strip():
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


def _settings_to_dict(settings: Settings) -> dict[str, Any]:
    return {
        "schema_version": "1.0",
        "model": settings.model.strip(),
        "max_calls": settings.max_calls,
        "max_tools": settings.max_tools,
        "max_seconds": settings.max_seconds,
        "max_tokens": settings.max_tokens,
        "max_cost_usd": str(settings.max_cost_usd),
        "context_tokens": settings.context_tokens,
        "output_tokens": settings.output_tokens,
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

    parsed = Settings(
        model=raw.get("model", defaults.model),
        max_calls=raw.get("max_calls", defaults.max_calls),
        max_tools=raw.get("max_tools", defaults.max_tools),
        max_seconds=raw.get("max_seconds", defaults.max_seconds),
        max_tokens=raw.get("max_tokens", defaults.max_tokens),
        max_cost_usd=cost,
        context_tokens=raw.get("context_tokens", defaults.context_tokens),
        output_tokens=raw.get("output_tokens", defaults.output_tokens),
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


def save_key(
    key: str,
    *,
    base_dir: Path | None = None,
    protect_fn: ProtectFn | None = None,
) -> None:
    """Protect and store API key via Windows DPAPI; never falls back to plaintext."""
    cleaned = key.strip() if isinstance(key, str) else ""
    if not cleaned:
        raise InputError("AUTH_MISSING", "API key must be non-empty.")
    if any(ord(c) < 32 for c in cleaned):
        raise InputError("AUTH_INVALID", "API key contains control characters.")

    protector = protect_fn or _default_dpapi_protect
    blob = protector(cleaned.encode("utf-8"))
    if not isinstance(blob, (bytes, bytearray)) or bytes(blob) == cleaned.encode("utf-8"):
        raise PolicyError("CREDENTIAL_STORE_FAILED", "Credential protector did not encrypt key.")

    path = config_dir(base_dir) / KEY_FILENAME
    _atomic_write_bytes(path, bytes(blob), private=True)


def load_key(
    *,
    base_dir: Path | None = None,
    unprotect_fn: UnprotectFn | None = None,
) -> str | None:
    """Load DPAPI-protected API key; warns and returns None if corrupt or unavailable."""
    path = config_dir(base_dir) / KEY_FILENAME
    if not path.exists():
        return None
    try:
        blob = path.read_bytes()
        if not blob:
            _record_warning("Warning: saved key.dpapi is empty; please re-enter your API key.")
            return None
        unprotector = unprotect_fn or _default_dpapi_unprotect
        plain = unprotector(blob).decode("utf-8").strip()
        if not plain:
            _record_warning("Warning: saved key.dpapi was blank; please re-enter your API key.")
            return None
        return plain
    except Exception as exc:
        _record_warning(
            f"Warning: saved API key could not be decrypted ({type(exc).__name__}); "
            "please re-enter your API key."
        )
        return None


def delete_key(*, base_dir: Path | None = None) -> None:
    """Delete saved encrypted credential blob if it exists."""
    path = config_dir(base_dir) / KEY_FILENAME
    path.unlink(missing_ok=True)


def resolve_key(
    explicit: str | None = None,
    *,
    base_dir: Path | None = None,
    unprotect_fn: UnprotectFn | None = None,
) -> str:
    """Resolve API key with precedence: explicit > DEEPSEEK_API_KEY env > DPAPI store."""
    if isinstance(explicit, str) and explicit.strip():
        return explicit.strip()

    env_val = os.environ.get(API_KEY_ENV_VAR, "").strip()
    if env_val:
        return env_val

    stored = load_key(base_dir=base_dir, unprotect_fn=unprotect_fn)
    if stored:
        return stored

    raise InputError(
        "AUTH_MISSING",
        "DeepSeek API key not provided. Set it in the UI, DEEPSEEK_API_KEY, or DPAPI store.",
    )
