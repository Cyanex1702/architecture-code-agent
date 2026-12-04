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


@dataclass(slots=True)
class Settings:
    model: str = "deepseek-v4-pro"
    max_calls: int = 60
    max_tools: int = 180
    max_seconds: int = 1200
    max_tokens: int = 1_000_000
    max_cost_usd: Decimal = field(default_factory=lambda: Decimal("3.00"))
    context_tokens: int = 48_000
    output_tokens: int = 8_192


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
