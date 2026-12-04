"""Tests for Budget accounting/reservations and deterministic Context compaction."""

from __future__ import annotations

import json
from decimal import Decimal
from pathlib import Path

import pytest

from agent_app.budget import MIN_USEFUL_OUTPUT_TOKENS, Budget
from agent_app.context import Context, checkpoint
from agent_app.errors import BudgetError
from agent_app.models import ModelTurn, Settings, ToolCall, ToolResult, Usage
from agent_app.plan import PlanStore
from agent_app.preprocess import preprocess
from agent_app.workspace import Workspace


class _FakeClock:
    def __init__(self) -> None:
        self.now = 100.0

    def __call__(self) -> float:
        return self.now


def test_budget_reservation_settlement_and_missing_usage() -> None:
    clock = _FakeClock()
    settings = Settings(
        max_calls=5,
        max_tools=10,
        max_seconds=60,
        max_tokens=5000,
        max_cost_usd=Decimal("1.00"),
        context_tokens=4096,
        output_tokens=1024,
    )
    budget = Budget(settings, clock=clock)

    res1 = budget.reserve(1000, 1024)
    assert res1.attempt_id == 1
    assert res1.output_tokens == 1024
    budget.settle(res1, Usage(input_tokens=900, output_tokens=200, cached_input_tokens=500))
    assert budget.calls_used == 1
    assert budget.total_tokens == 1100
    assert budget.estimated_cost_usd > Decimal("0")

    # Missing usage settles conservatively with reserved amounts
    res2 = budget.reserve(500, 800)
    budget.settle(res2, None)
    assert budget.total_tokens == 1100 + 500 + 800

    # Tool budget
    for _ in range(10):
        budget.charge_tool()
    with pytest.raises(BudgetError):
        budget.charge_tool()


def test_budget_time_token_and_cost_limits() -> None:
    clock = _FakeClock()
    s1 = Settings(max_seconds=10)
    b1 = Budget(s1, clock=clock)
    clock.now += 10.0
    with pytest.raises(BudgetError):
        b1.reserve(100, 512)

    s2 = Settings(max_tokens=1500, context_tokens=4096, output_tokens=1024)
    b2 = Budget(s2, clock=clock)
    with pytest.raises(BudgetError):
        b2.reserve(1500 - MIN_USEFUL_OUTPUT_TOKENS + 1, 1024)

    s3 = Settings(max_cost_usd=Decimal("0.001"), context_tokens=4096, output_tokens=1024)
    b3 = Budget(s3, clock=clock)
    with pytest.raises(BudgetError):
        b3.reserve(2000, 1024)


def test_context_compacts_complete_batches_and_preserves_checkpoint(
    tmp_path: Path, tiny_fixture_paths: tuple[Path, Path]
) -> None:
    doc_p, view_p = tiny_fixture_paths
    arch = preprocess(doc_p.read_text(encoding="utf-8"), view_p.read_text(encoding="utf-8"))
    ws = Workspace.create(tmp_path)
    ws.atomic_write("app.py", "print('hello')\n", create_only=True)
    plan = PlanStore(ws, arch)

    cp = checkpoint(ws, arch, plan.get(), {"commands": []})
    assert (ws.meta / "checkpoint.json").is_file()
    assert cp["file_count"] == 1

    settings = Settings(context_tokens=4096, output_tokens=1024)
    ctx = Context("SYSTEM", {"phase": "GENERATE"}, settings)

    big_payload = "x" * 3500
    for i in range(4):
        c = ToolCall(id=f"call_{i}", name="read_file", arguments="{}")
        t = ModelTurn(content=None, calls=[c], finish_reason="tool_calls", usage=None)
        r = ToolResult(ok=True, code="OK", data={"chunk": big_payload})
        ctx.append_turn(t, [r])

    msgs = ctx.pack(cp, [])
    assert ctx.compacted_last_pack is True
    assert ctx.compaction_count >= 1

    # Verify no orphaned tool result or unmatched assistant tool_calls
    assistant_call_ids: list[str] = []
    tool_call_ids: list[str] = []
    for m in msgs:
        if m["role"] == "assistant" and "tool_calls" in m:
            assistant_call_ids.extend(tc["id"] for tc in m["tool_calls"])
        elif m["role"] == "tool":
            tool_call_ids.append(m["tool_call_id"])
    assert assistant_call_ids == tool_call_ids

    # Seed includes authoritative checkpoint
    seed_obj = json.loads(msgs[1]["content"])
    assert seed_obj["checkpoint"]["manifest_hash"] == cp["manifest_hash"]
