"""Decimal token, call, tool, wall-time, and cost budget accounting."""

from __future__ import annotations

import json
import math
import time
from collections.abc import Callable
from dataclasses import dataclass
from decimal import Decimal

from .errors import BudgetError
from .models import Json, Messages, Settings, Usage

PRICE_VERSION = "2026-12-04"
MILLION = Decimal("1000000")
# Conservative peak rates observed 2026-12-04 for deepseek-v4-pro (estimates only)
PEAK_INPUT_USD_PER_M = Decimal("1.32")
PEAK_CACHED_INPUT_USD_PER_M = Decimal("0.044")
PEAK_OUTPUT_USD_PER_M = Decimal("3.96")
MIN_USEFUL_OUTPUT_TOKENS = 512


@dataclass(slots=True)
class Reservation:
    attempt_id: int
    input_tokens: int
    output_tokens: int
    estimated_cost_usd: Decimal
    settled: bool = False


def _cost_usd(input_tokens: int, output_tokens: int, cached_input_tokens: int = 0) -> Decimal:
    cached = min(max(0, cached_input_tokens), max(0, input_tokens))
    uncached = max(0, input_tokens - cached)
    out = max(0, output_tokens)
    return (
        (Decimal(uncached) * PEAK_INPUT_USD_PER_M / MILLION)
        + (Decimal(cached) * PEAK_CACHED_INPUT_USD_PER_M / MILLION)
        + (Decimal(out) * PEAK_OUTPUT_USD_PER_M / MILLION)
    )


class Budget:
    """Tracks actual HTTP attempts, tool calls, wall clock, tokens, and estimated USD cost."""

    def __init__(
        self,
        settings: Settings,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._settings = settings
        self._clock = clock
        self._start_time = clock()

        self._calls_used = 0
        self._tools_used = 0
        self._input_tokens = 0
        self._output_tokens = 0
        self._cached_input_tokens = 0
        self._estimated_cost_usd = Decimal("0")

        self._reserved_tokens = 0
        self._reserved_cost_usd = Decimal("0")
        self._estimated_fallback_calls = 0
        self._cancelled_unknown_calls = 0

    @property
    def calls_used(self) -> int:
        return self._calls_used

    @property
    def tools_used(self) -> int:
        return self._tools_used

    @property
    def total_tokens(self) -> int:
        return self._input_tokens + self._output_tokens

    @property
    def estimated_cost_usd(self) -> Decimal:
        return self._estimated_cost_usd

    @property
    def cancelled_unknown_calls(self) -> int:
        return self._cancelled_unknown_calls

    def usage(self) -> Usage:
        return Usage(
            input_tokens=self._input_tokens,
            output_tokens=self._output_tokens,
            cached_input_tokens=self._cached_input_tokens,
        )

    def remaining_seconds(self) -> float:
        elapsed = max(0.0, self._clock() - self._start_time)
        return max(0.0, float(self._settings.max_seconds) - elapsed)

    def estimate_tokens(self, messages: Messages, tools: list[Json]) -> int:
        """Conservative preflight token estimate using UTF-8 bytes plus structural overhead."""
        msg_bytes = len(
            json.dumps(messages, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        )
        tool_bytes = len(
            json.dumps(tools, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        )
        # ~3 bytes/token conservative lower bound on byte/token ratio + message/schema overhead
        raw_est = math.ceil((msg_bytes + tool_bytes) / 3)
        overhead = len(messages) * 8 + len(tools) * 12 + 64
        return int(math.ceil((raw_est + overhead) * 1.10))

    def check(self) -> None:
        """Raise BudgetError if any hard run limit has been reached or exceeded."""
        elapsed = max(0.0, self._clock() - self._start_time)
        if elapsed >= self._settings.max_seconds:
            raise BudgetError(
                "BUDGET_EXCEEDED",
                f"Wall-time limit ({self._settings.max_seconds}s) reached.",
            )
        if self._calls_used >= self._settings.max_calls:
            raise BudgetError(
                "BUDGET_EXCEEDED",
                f"HTTP attempt cap ({self._settings.max_calls}) reached.",
            )
        if self._tools_used >= self._settings.max_tools:
            raise BudgetError(
                "BUDGET_EXCEEDED",
                f"Tool call cap ({self._settings.max_tools}) reached.",
            )
        if self.total_tokens + self._reserved_tokens >= self._settings.max_tokens:
            raise BudgetError(
                "BUDGET_EXCEEDED",
                f"Token cap ({self._settings.max_tokens}) reached.",
            )
        if (
            self._settings.provider == "deepseek"
            and self._estimated_cost_usd + self._reserved_cost_usd >= self._settings.max_cost_usd
        ):
            raise BudgetError(
                "BUDGET_EXCEEDED",
                f"Estimated cost cap (${self._settings.max_cost_usd}) reached.",
            )

    def charge_tool(self) -> None:
        """Validate wall time and tool budget, then consume one tool dispatch."""
        elapsed = max(0.0, self._clock() - self._start_time)
        if elapsed >= self._settings.max_seconds:
            raise BudgetError(
                "BUDGET_EXCEEDED",
                f"Wall-time limit ({self._settings.max_seconds}s) reached.",
            )
        if self._tools_used >= self._settings.max_tools:
            raise BudgetError(
                "BUDGET_EXCEEDED",
                f"Tool call cap ({self._settings.max_tools}) reached.",
            )
        self._tools_used += 1

    def reserve(self, input_tokens: int, output_tokens: int) -> Reservation:
        """Reserve budget for a single actual HTTP model attempt."""
        self.check()
        if input_tokens > self._settings.context_tokens:
            raise BudgetError(
                "CONTEXT_LIMIT",
                f"Input estimate ({input_tokens}) exceeds context_tokens "
                f"({self._settings.context_tokens}).",
            )

        rem_tokens = self._settings.max_tokens - (self.total_tokens + self._reserved_tokens)
        avail_for_output = rem_tokens - input_tokens
        if avail_for_output < MIN_USEFUL_OUTPUT_TOKENS:
            raise BudgetError(
                "BUDGET_EXCEEDED",
                "Remaining token budget leaves fewer than 512 tokens for model output.",
            )

        capped_output = min(output_tokens, self._settings.output_tokens, avail_for_output)
        if self._settings.provider == "deepseek":
            rem_cost = self._settings.max_cost_usd - (
                self._estimated_cost_usd + self._reserved_cost_usd
            )
            input_cost = _cost_usd(input_tokens, 0, 0)
            if input_cost >= rem_cost:
                raise BudgetError(
                    "BUDGET_EXCEEDED", "Remaining USD budget cannot cover input tokens."
                )

            max_output_by_cost = int(
                ((rem_cost - input_cost) * MILLION / PEAK_OUTPUT_USD_PER_M).to_integral_value()
            )
            capped_output = min(capped_output, max_output_by_cost)
            if capped_output < MIN_USEFUL_OUTPUT_TOKENS:
                raise BudgetError(
                    "BUDGET_EXCEEDED",
                    "Remaining USD budget leaves fewer than 512 output tokens.",
                )
            est_cost = _cost_usd(input_tokens, capped_output, 0)
        else:
            est_cost = Decimal("0")

        self._calls_used += 1
        self._reserved_tokens += input_tokens + capped_output
        self._reserved_cost_usd += est_cost
        return Reservation(
            attempt_id=self._calls_used,
            input_tokens=input_tokens,
            output_tokens=capped_output,
            estimated_cost_usd=est_cost,
        )

    def settle(
        self,
        reservation: Reservation,
        usage: Usage | None,
        *,
        charge_estimate: bool = True,
        cancelled_unknown: bool = False,
    ) -> None:
        """Settle a reservation with actual usage or optional timeout/missing-usage estimate."""
        if reservation.settled:
            return
        reservation.settled = True
        self._reserved_tokens = max(
            0, self._reserved_tokens - (reservation.input_tokens + reservation.output_tokens)
        )
        self._reserved_cost_usd = max(
            Decimal("0"), self._reserved_cost_usd - reservation.estimated_cost_usd
        )

        if usage is None:
            if cancelled_unknown:
                self._estimated_fallback_calls += 1
                self._cancelled_unknown_calls += 1
                return
            if not charge_estimate:
                return
            self._estimated_fallback_calls += 1
            self._input_tokens += reservation.input_tokens
            self._output_tokens += reservation.output_tokens
            if self._settings.provider == "deepseek":
                self._estimated_cost_usd += reservation.estimated_cost_usd
            return

        inp = max(0, int(usage.input_tokens))
        out = max(0, int(usage.output_tokens))
        cached = max(0, int(usage.cached_input_tokens or 0))
        self._input_tokens += inp
        self._output_tokens += out
        self._cached_input_tokens += min(cached, inp)
        if self._settings.provider == "deepseek":
            self._estimated_cost_usd += _cost_usd(inp, out, cached)

    def cost_display(self) -> str:
        """Return human-readable cost display string per provider rules."""
        if self._settings.provider == "ollama":
            return "cost: $0 (local)"
        if self._settings.provider != "deepseek":
            return "cost: unknown (non-DeepSeek provider)"
        return f"${self._estimated_cost_usd.quantize(Decimal('0.000001'))}"

    def snapshot(self) -> Json:
        """Return redacted-safe serializable budget usage snapshot."""
        return {
            "provider": self._settings.provider,
            "price_version": PRICE_VERSION if self._settings.provider == "deepseek" else "n/a",
            "calls_used": self._calls_used,
            "max_calls": self._settings.max_calls,
            "tools_used": self._tools_used,
            "max_tools": self._settings.max_tools,
            "elapsed_seconds": round(max(0.0, self._clock() - self._start_time), 3),
            "max_seconds": self._settings.max_seconds,
            "input_tokens": self._input_tokens,
            "output_tokens": self._output_tokens,
            "cached_input_tokens": self._cached_input_tokens,
            "total_tokens": self.total_tokens,
            "max_tokens": self._settings.max_tokens,
            "estimated_cost_usd": str(self._estimated_cost_usd.quantize(Decimal("0.000001"))),
            "cost_display": self.cost_display(),
            "max_cost_usd": str(self._settings.max_cost_usd),
            "estimated_fallback_calls": self._estimated_fallback_calls,
            "cancelled_unknown_calls": self._cancelled_unknown_calls,
        }
