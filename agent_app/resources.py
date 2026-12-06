"""Prompt and JSON schema resource loader (source and PyInstaller frozen modes)."""

from __future__ import annotations

import json
import sys
from pathlib import Path

from jsonschema import Draft202012Validator

from .errors import InputError
from .models import Json

KNOWN_PROMPTS = frozenset({"plan", "generate", "verify"})
KNOWN_SCHEMAS = frozenset({"architecture", "tools"})


def _assets_root() -> Path:
    pkg_assets = Path(__file__).resolve().parent / "assets"
    if pkg_assets.is_dir():
        return pkg_assets
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        frozen_assets = Path(meipass) / "agent_app" / "assets"
        if frozen_assets.is_dir():
            return frozen_assets
    raise InputError("RESOURCE_MISSING", "Bundled agent_app assets directory could not be located.")


def load_prompt(name: str) -> str:
    """Load one of the known runtime system prompts ('plan', 'generate', 'verify')."""
    if name not in KNOWN_PROMPTS:
        raise InputError("RESOURCE_UNKNOWN", f"Unknown prompt resource: {name!r}")
    path = _assets_root() / "prompts" / f"{name}.txt"
    if not path.is_file():
        raise InputError("RESOURCE_MISSING", f"Missing prompt resource: {path.name}")
    return path.read_text(encoding="utf-8")


def load_plan_example() -> Json:
    """Load the worked example submit_plan arguments object."""
    path = _assets_root() / "prompts" / "plan_example.json"
    if not path.is_file():
        raise InputError("RESOURCE_MISSING", f"Missing prompt resource: {path.name}")
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise InputError("SCHEMA_INVALID", "plan_example.json must be a JSON object.")
    return data


def load_plan_prompt(provider: str = "deepseek") -> str:
    """Load the PLAN prompt, appending worked example addendum only for non-DeepSeek."""
    base = load_prompt("plan")
    if provider == "deepseek":
        return base
    root = _assets_root() / "prompts"
    addendum_path = root / "plan_local_addendum.txt"
    example_path = root / "plan_example.json"
    if not addendum_path.is_file() or not example_path.is_file():
        raise InputError("RESOURCE_MISSING", "Missing non-DeepSeek PLAN addendum/example assets.")
    addendum = addendum_path.read_text(encoding="utf-8").rstrip()
    example_text = example_path.read_text(encoding="utf-8").strip()
    return f"{base.rstrip()}\n\n{addendum}\n{example_text}\n"


def load_generate_prompt(provider: str = "deepseek") -> str:
    """Load the GENERATE prompt, appending local write_file guidance only for non-DeepSeek."""
    base = load_prompt("generate")
    if provider == "deepseek":
        return base
    addendum_path = _assets_root() / "prompts" / "generate_local_addendum.txt"
    if not addendum_path.is_file():
        raise InputError("RESOURCE_MISSING", "Missing non-DeepSeek GENERATE addendum asset.")
    addendum = addendum_path.read_text(encoding="utf-8").rstrip()
    return f"{base.rstrip()}\n\n{addendum}\n"


def load_schema(name: str) -> Json | list[Json]:
    """Load and validate one of the known JSON schemas ('architecture', 'tools')."""
    if name not in KNOWN_SCHEMAS:
        raise InputError("RESOURCE_UNKNOWN", f"Unknown schema resource: {name!r}")
    path = _assets_root() / "schemas" / f"{name}.json"
    if not path.is_file():
        raise InputError("RESOURCE_MISSING", f"Missing schema resource: {path.name}")
    data = json.loads(path.read_text(encoding="utf-8"))
    if name == "architecture":
        if not isinstance(data, dict):
            raise InputError("SCHEMA_INVALID", "architecture.json must be a JSON object.")
        Draft202012Validator.check_schema(data)
    elif name == "tools":
        if not isinstance(data, list):
            raise InputError("SCHEMA_INVALID", "tools.json must be a JSON array.")
        for tool in data:
            params = tool.get("function", {}).get("parameters")
            if not isinstance(params, dict):
                raise InputError("SCHEMA_INVALID", "Each tool schema must define parameters.")
            Draft202012Validator.check_schema(params)
    return data
