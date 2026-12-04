"""Deterministic context packing, batch-preserving compaction, and authoritative checkpoints."""

from __future__ import annotations

import copy
import json

from .budget import Budget
from .models import Json, Messages, ModelTurn, Settings, ToolCall, ToolResult, utc_now_iso
from .workspace import Workspace


def assistant_message_from_turn(turn: ModelTurn, *, thinking: bool = False) -> Json:
    """Serialize ModelTurn into an OpenAI-compatible assistant message."""
    msg: Json = {"role": "assistant", "content": turn.content}
    if thinking and turn.reasoning_content is not None:
        msg["reasoning_content"] = turn.reasoning_content
    if turn.calls:
        msg["tool_calls"] = [
            {
                "id": c.id,
                "type": "function",
                "function": {"name": c.name, "arguments": c.arguments},
            }
            for c in turn.calls
        ]
    return msg


def tool_message_from_result(call: ToolCall, result: ToolResult) -> Json:
    """Serialize ToolResult paired with ToolCall into an OpenAI-compatible tool message."""
    payload = json.dumps(
        {"ok": result.ok, "code": result.code, "data": result.data},
        ensure_ascii=False,
        separators=(",", ":"),
    )
    return {"role": "tool", "tool_call_id": call.id, "content": payload}


class Context:
    """Manages bounded phase conversation history and deterministic checkpoint packing."""

    def __init__(self, system_prompt: str, seed: Json, settings: Settings) -> None:
        self._system_prompt = system_prompt
        self._seed = copy.deepcopy(seed)
        self._settings = settings
        self._batches: list[list[Json]] = []
        self._compaction_count = 0
        self._compacted_last_pack = False
        self._budget_helper = Budget(settings)

    @property
    def compaction_count(self) -> int:
        return self._compaction_count

    @property
    def compacted_last_pack(self) -> bool:
        return self._compacted_last_pack

    @property
    def batch_count(self) -> int:
        return len(self._batches)

    def reset_batches(self) -> None:
        """Drop all transient conversation batches, preserving system prompt and seed."""
        self._batches.clear()

    def inject_user_note(self, text: str) -> None:
        """Append a host reminder message as its own batch."""
        self._batches.append([{"role": "user", "content": text}])

    def append_turn(self, turn: ModelTurn, results: list[ToolResult]) -> None:
        """Append an indivisible assistant turn + matching tool results batch."""
        if len(turn.calls) != len(results):
            raise ValueError(
                f"ToolCall count ({len(turn.calls)}) must match ToolResult count ({len(results)})."
            )
        batch: list[Json] = [assistant_message_from_turn(turn, thinking=False)]
        for call, res in zip(turn.calls, results, strict=True):
            batch.append(tool_message_from_result(call, res))
        self._batches.append(batch)

    def _build_seed_payload(self, checkpoint: Json, *, compact_files: bool = False) -> Json:
        seed_copy = copy.deepcopy(self._seed)
        cp_copy = copy.deepcopy(checkpoint)
        if compact_files and isinstance(cp_copy.get("project_files"), dict):
            files_map = cp_copy["project_files"]
            keys = sorted(files_map.keys())
            cp_copy["project_files"] = {
                "truncated": True,
                "total_files": len(keys),
                "sample_paths": keys[:40],
            }
        seed_copy["checkpoint"] = cp_copy
        return seed_copy

    def pack(self, checkpoint: Json, tools: list[Json]) -> Messages:
        """Pack system prompt, authoritative seed+checkpoint, and recent complete batches."""
        self._compacted_last_pack = False
        threshold = int(self._settings.context_tokens * 0.75)

        def assemble(compact_files: bool = False) -> Messages:
            seed_json = json.dumps(
                self._build_seed_payload(checkpoint, compact_files=compact_files),
                ensure_ascii=False,
                separators=(",", ":"),
            )
            msgs: Messages = [
                {"role": "system", "content": self._system_prompt},
                {"role": "user", "content": seed_json},
            ]
            for batch in self._batches:
                msgs.extend(batch)
            return msgs

        messages = assemble(compact_files=False)
        est = self._budget_helper.estimate_tokens(messages, tools)

        # Compact oldest complete batches first, never splitting assistant/tool pairs
        while est > threshold and self._batches:
            self._batches.pop(0)
            self._compaction_count += 1
            self._compacted_last_pack = True
            messages = assemble(compact_files=False)
            est = self._budget_helper.estimate_tokens(messages, tools)

        # If seed alone exceeds context budget, compact project file listing in checkpoint
        if est > threshold:
            messages = assemble(compact_files=True)
        return messages


def checkpoint(
    workspace: Workspace,
    architecture: Json,
    plan: Json,
    evidence: Json,
) -> Json:
    """Build and atomically persist authoritative host checkpoint.json."""
    snap = workspace.snapshot()
    plan_inner = plan.get("plan") if isinstance(plan, dict) else None
    todos_summary: list[Json] = []
    if isinstance(plan_inner, dict):
        for todo in plan_inner.get("todos", []):
            todos_summary.append(
                {
                    "id": todo["id"],
                    "status": todo["status"],
                    "evidence_count": len(todo.get("evidence", [])),
                }
            )

    cp: Json = {
        "schema_version": "1.0",
        "updated_at": utc_now_iso(),
        "manifest_hash": snap["manifest_hash"],
        "file_count": snap["file_count"],
        "total_bytes": snap["total_bytes"],
        "project_files": snap["files"],
        "plan_revision": plan.get("revision", 0) if isinstance(plan, dict) else 0,
        "todos": todos_summary,
        "requirements_count": len(architecture.get("requirements", [])),
        "diagrams_count": len(architecture.get("diagrams", [])),
        "evidence": copy.deepcopy(evidence),
    }
    workspace.write_meta("checkpoint.json", cp)
    return cp
