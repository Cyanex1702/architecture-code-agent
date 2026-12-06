"""Typed errors and stable error codes."""

from __future__ import annotations

from .models import Cancel, Json


class AgentError(Exception):
    """Base typed error with stable error code."""

    def __init__(
        self,
        code: str,
        message: str,
        retryable: bool = False,
        *,
        details: Json | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.retryable = retryable
        self.details = details

    def __str__(self) -> str:
        return f"[{self.code}] {self.message}"


class InputError(AgentError):
    """Invalid user inputs, config, or architecture files."""


class PolicyError(AgentError):
    """Security, path, schema, or phase policy violation."""


class BudgetError(AgentError):
    """Token, call, tool, wall-time, or cost cap reached."""


class ProviderError(AgentError):
    """DeepSeek API / HTTP / protocol failure."""


class Cancelled(AgentError):
    """Run cancelled by user signal."""

    def __init__(
        self,
        code: str = "CANCELLED",
        message: str = "Operation cancelled.",
        retryable: bool = False,
    ) -> None:
        super().__init__(code=code, message=message, retryable=retryable)


def check_cancel(cancel: Cancel | None) -> None:
    """Raise Cancelled if cancellation event is set."""
    if cancel is not None and cancel.is_set():
        raise Cancelled("CANCELLED", "Run cancelled by user.")
