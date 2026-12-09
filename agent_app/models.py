"""Pure typed data contracts for Architecture Code Agent."""

from __future__ import annotations

import threading
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import Decimal
from enum import StrEnum
from pathlib import Path
from typing import Any

Json = dict[str, Any]
Messages = list[Json]
Cancel = threading.Event


def utc_now_iso() -> str:
    """Return current UTC timestamp in ISO-8601 format."""
    return datetime.now(UTC).isoformat().replace("+00:00", "Z")


class Phase(StrEnum):
    PREPROCESS = "PREPROCESS"
    PLAN = "PLAN"
    GENERATE = "GENERATE"
    VERIFY = "VERIFY"
    REPORT = "REPORT"


class RunStatus(StrEnum):
    SUCCESS = "SUCCESS"
    PARTIAL = "PARTIAL"
    FAILED = "FAILED"
    CANCELLED = "CANCELLED"


DEEPSEEK_BASE_URL = "https://api.deepseek.com"
OLLAMA_BASE_URL = "http://localhost:11434/v1"
OPENROUTER_BASE_URL = "https://openrouter.ai/api/v1"
VALID_PROVIDERS = ("deepseek", "ollama", "openrouter", "custom")
VALID_TARGET_MODES = ("desktop", "auto")
PROVIDER_PRESETS: dict[str, str] = {
    "deepseek": DEEPSEEK_BASE_URL,
    "ollama": OLLAMA_BASE_URL,
    "openrouter": OPENROUTER_BASE_URL,
    "custom": "",
}
OLLAMA_DUMMY_KEY = "ollama"
_UNSET_STR: Any = object()
_UNSET_FLOAT: Any = object()


@dataclass(slots=True)
class Settings:
    model: str = _UNSET_STR
    max_calls: int = 60
    max_tools: int = 180
    max_seconds: int = 1200
    max_tokens: int = 1_000_000
    max_cost_usd: Decimal = field(default_factory=lambda: Decimal("3.00"))
    context_tokens: int = 48_000
    output_tokens: int = 8_192
    provider: str = "deepseek"
    base_url: str = _UNSET_STR
    loop_cap_scale: float = _UNSET_FLOAT
    target_mode: str = "desktop"

    def __post_init__(self) -> None:
        if not self.provider:
            self.provider = "deepseek"
        if not self.target_mode:
            self.target_mode = "desktop"
        if self.base_url is _UNSET_STR:
            self.base_url = PROVIDER_PRESETS.get(self.provider, "")
        if self.model is _UNSET_STR:
            self.model = "deepseek-v4-pro" if self.provider == "deepseek" else ""
        if self.loop_cap_scale is _UNSET_FLOAT:
            self.loop_cap_scale = 1.0 if self.provider == "deepseek" else 3.0


@dataclass(slots=True)
class RunRequest:
    doc: Path
    views: Path
    output_parent: Path
    settings: Settings
    allow_execution: bool = False


@dataclass(slots=True)
class RunEvent:
    kind: str
    phase: Phase
    message: str
    data: Json
    at: str


@dataclass(slots=True)
class Usage:
    input_tokens: int
    output_tokens: int
    cached_input_tokens: int | None = None


@dataclass(slots=True)
class ToolCall:
    id: str
    name: str
    arguments: str


@dataclass(slots=True)
class ModelTurn:
    content: str | None
    calls: list[ToolCall]
    finish_reason: str
    usage: Usage | None
    reasoning_content: str | None = None
    had_prose_tool_call: bool = False
    prose_trailing_snippet: str | None = None


@dataclass(slots=True)
class ToolResult:
    ok: bool
    code: str
    data: Json


@dataclass(slots=True)
class ApprovalRequest:
    recipe: str
    argv: list[str]
    cwd: Path
    manifest_hash: str
    warning: str


@dataclass(slots=True)
class RunResult:
    status: RunStatus
    root: Path | None
    reason: str
    usage: Usage
    estimated_cost_usd: Decimal


Emit = Callable[[RunEvent], None]
Approve = Callable[[ApprovalRequest], bool]
