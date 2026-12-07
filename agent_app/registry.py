"""Validated tool schema registry, phase gating, and dispatch."""

from __future__ import annotations

import copy
import json
from collections.abc import Callable, Mapping
from typing import Any

from jsonschema import Draft202012Validator

from .coerce import normalize_tool_args
from .errors import AgentError, BudgetError, Cancelled, PolicyError, check_cancel
from .feedback import format_schema_errors, summarize_schema_errors
from .file_tools import MAX_TOOL_RESULT_BYTES, edit_file, list_dir, read_file, write_file
from .models import Cancel, Json, Phase, ToolCall, ToolResult
from .plan import PlanStore
from .preprocess import source_excerpt
from .resources import load_schema
from .workspace import Workspace

MAX_TOOL_ARGS_BYTES = 512 * 1024

_PHASE_ALLOWED_TOOLS: dict[Phase, frozenset[str]] = {
    Phase.PREPROCESS: frozenset(),
    Phase.PLAN: frozenset(
        {
            "read_architecture",
            "read_source",
            "list_dir",
            "read_file",
            "submit_plan",
            "finish_phase",
        }
    ),
    Phase.GENERATE: frozenset(
        {
            "read_architecture",
            "read_source",
            "list_dir",
            "read_file",
            "write_file",
            "edit_file",
            "update_todo",
            "finish_phase",
        }
    ),
    Phase.VERIFY: frozenset(
        {
            "read_architecture",
            "read_source",
            "list_dir",
            "read_file",
            "write_file",
            "edit_file",
            "update_todo",
            "run_command",
            "finish_phase",
        }
    ),
    Phase.REPORT: frozenset(),
}


def _reject_duplicate_keys(pairs: list[tuple[str, Any]]) -> Json:
    obj: Json = {}
    for k, v in pairs:
        if k in obj:
            raise ValueError(f"Duplicate JSON key: {k!r}")
        obj[k] = v
    return obj


def _reject_nonfinite_constant(val: str) -> Any:
    raise ValueError(f"Non-standard JSON constant forbidden: {val!r}")


def _json_byte_len(data: Any) -> int:
    return len(json.dumps(data, ensure_ascii=False).encode("utf-8"))


def _last_nonempty_tail_line(stderr_tail: Any, stdout_tail: Any, fallback: str = "") -> str:
    for candidate in (stderr_tail, stdout_tail):
        if isinstance(candidate, str) and candidate.strip():
            lines = [ln.strip() for ln in candidate.splitlines() if ln.strip()]
            if lines:
                return lines[-1][:300]
    return fallback[:300]


def _summarize_item(item: Any) -> tuple[Any, list[str]]:
    """Create bounded summary of an oversized architecture item while preserving provenance."""
    if not isinstance(item, dict):
        return item, []
    copy_item = copy.deepcopy(item)
    truncated: list[str] = []
    for field_name in ("raw", "text"):
        val = copy_item.get(field_name)
        if isinstance(val, str) and len(val.encode("utf-8")) > 1024:
            copy_item[field_name] = val[:400] + "... [truncated; use read_source]"
            truncated.append(field_name)
    for list_field in ("entities", "edges", "messages", "transitions", "statements"):
        val = copy_item.get(list_field)
        if isinstance(val, list) and len(val) > 25:
            copy_item[list_field] = val[:25]
            truncated.append(list_field)
    if truncated:
        copy_item["truncated_fields"] = truncated
    return copy_item, truncated


class ToolRegistry:
    """Validates tool schemas, enforces phase gates, and dispatches workspace/plan tools."""

    def __init__(
        self,
        workspace: Workspace,
        architecture: Json,
        sources: Mapping[str, str],
        plan: PlanStore,
        runner: Any,
        budget: Any,
        cancel: Cancel,
        record_command: Callable[[Any], None],
        *,
        provider: str = "deepseek",
    ) -> None:
        self._workspace = workspace
        self._architecture = architecture
        self._sources = sources
        self._plan = plan
        self._runner = runner
        self._budget = budget
        self._cancel = cancel
        self._record_command = record_command
        self._provider = provider
        self._completion_candidate: Json | None = None

        raw_schemas = load_schema("tools")
        assert isinstance(raw_schemas, list)
        self._all_schemas: list[Json] = raw_schemas
        self._schema_by_name: dict[str, Json] = {}
        self._validators: dict[str, Draft202012Validator] = {}
        for item in raw_schemas:
            name = item["function"]["name"]
            self._schema_by_name[name] = item
            self._validators[name] = Draft202012Validator(item["function"]["parameters"])

    def schemas(self, phase: Phase) -> list[Json]:
        """Return OpenAI tool definitions allowed in the given phase."""
        allowed = _PHASE_ALLOWED_TOOLS.get(phase, frozenset())
        return [copy.deepcopy(s) for s in self._all_schemas if s["function"]["name"] in allowed]

    def completion_candidate(self) -> Json | None:
        return copy.deepcopy(self._completion_candidate)

    def reset_completion_candidate(self) -> None:
        self._completion_candidate = None

    def _next_missing_planned_file(self) -> str | None:
        plan_doc = self._plan.get() or {}
        plan_inner = plan_doc.get("plan")
        if not isinstance(plan_inner, dict):
            return None
        for entry in plan_inner.get("files", []):
            if not isinstance(entry, dict):
                continue
            rel = entry.get("path")
            if isinstance(rel, str) and rel and not (self._workspace.project / rel).is_file():
                return rel
        return None

    def _parse_and_validate(self, call: ToolCall, phase: Phase) -> tuple[Json, list[str]]:
        if call.name not in self._schema_by_name:
            raise PolicyError("UNKNOWN_TOOL", f"Unknown tool name: {call.name!r}")
        if call.name == "submit_plan" and phase != Phase.PLAN:
            if phase == Phase.GENERATE:
                next_file = self._next_missing_planned_file()
                if next_file:
                    msg = (
                        "The plan is already approved. You are in GENERATE. "
                        f"Write the next missing file: {next_file}."
                    )
                else:
                    msg = (
                        "The plan is already approved. You are in GENERATE and all planned "
                        "files exist. Call finish_phase with phase=GENERATE."
                    )
            else:
                msg = (
                    f"The plan is already approved. You are in {phase.value}. "
                    "Run verification commands or call finish_phase."
                )
            raise PolicyError("PHASE_DENIED", msg, details={"next_step": msg})
        if call.name not in _PHASE_ALLOWED_TOOLS.get(phase, frozenset()):
            raise PolicyError(
                "PHASE_DENIED",
                f"Tool {call.name!r} is not permitted during phase {phase.value}.",
            )
        if not isinstance(call.arguments, str):
            raise PolicyError("INVALID_ARGS", "Tool arguments must be a JSON string.")
        if len(call.arguments.encode("utf-8", errors="replace")) > MAX_TOOL_ARGS_BYTES:
            raise PolicyError(
                "INVALID_ARGS",
                f"Tool arguments exceed {MAX_TOOL_ARGS_BYTES} bytes.",
            )
        try:
            parsed = json.loads(
                call.arguments,
                object_pairs_hook=_reject_duplicate_keys,
                parse_constant=_reject_nonfinite_constant,
            )
        except ValueError as exc:
            raise PolicyError("INVALID_ARGS", f"Malformed JSON arguments: {exc}") from exc

        if not isinstance(parsed, dict):
            raise PolicyError("INVALID_ARGS", "Tool arguments JSON must decode to an object.")

        parsed, notes = normalize_tool_args(call.name, parsed, self._provider, self._plan.revision)

        validator = self._validators[call.name]
        errors = list(validator.iter_errors(parsed))
        if errors:
            param_schema = self._schema_by_name[call.name]["function"]["parameters"]
            formatted = format_schema_errors(errors, param_schema)
            details: Json = {"errors": formatted}
            hint = ""
            if call.name == "submit_plan":
                hint = "Minimal valid call: see the worked example in the system prompt."
                details["example"] = "submit_plan"
                details["hint"] = hint
            raise PolicyError(
                "INVALID_ARGS",
                summarize_schema_errors(formatted, hint=hint),
                details=details,
            )
        return parsed, notes

    def _dispatch_read_architecture(self, args: Json) -> ToolResult:
        section = args["section"]
        offset = args["offset"]
        limit = args["limit"]
        items = self._architecture.get(section, [])
        if not isinstance(items, list):
            return ToolResult(False, "INVALID_ARGS", {"message": f"Invalid section {section!r}"})

        total = len(items)
        page = items[offset : offset + limit]
        accepted: list[Any] = []
        truncated_fields: list[str] = []

        for item in page:
            candidate_item = item
            payload = {
                "section": section,
                "items": [*accepted, candidate_item],
                "total": total,
                "offset": offset,
                "next_offset": None,
                "truncated_fields": truncated_fields,
            }
            if _json_byte_len(payload) > MAX_TOOL_RESULT_BYTES:
                summarized, trunc = _summarize_item(item)
                for f in trunc:
                    if f not in truncated_fields:
                        truncated_fields.append(f)
                candidate_item = summarized
                payload["items"] = [*accepted, candidate_item]
                payload["truncated_fields"] = truncated_fields
                if _json_byte_len(payload) > MAX_TOOL_RESULT_BYTES:
                    if not accepted:
                        return ToolResult(
                            False,
                            "ITEM_TOO_LARGE",
                            {
                                "section": section,
                                "offset": offset,
                                "message": (
                                    "Single architecture item exceeds 24 KiB; use read_source."
                                ),
                            },
                        )
                    break
            accepted.append(candidate_item)

        next_offset = (offset + len(accepted)) if (offset + len(accepted)) < total else None
        return ToolResult(
            True,
            "OK",
            {
                "section": section,
                "items": accepted,
                "total": total,
                "offset": offset,
                "next_offset": next_offset,
                "truncated_fields": truncated_fields,
            },
        )

    def _dispatch_read_source(self, args: Json) -> ToolResult:
        source_id = args["source_id"]
        start_line = args["start_line"]
        max_lines = args["max_lines"]
        raw_text = source_excerpt(self._sources, source_id, start_line, start_line + max_lines - 1)
        all_lines = self._sources[source_id].replace("\r\n", "\n").split("\n")
        total_lines = len(all_lines)
        lines = raw_text.split("\n")

        selected: list[str] = []
        max_bytes = MAX_TOOL_RESULT_BYTES - 1024
        used = 0
        for idx, ln in enumerate(lines):
            b = len(ln.encode("utf-8")) + 1
            if not selected and b > max_bytes:
                return ToolResult(
                    False,
                    "LINE_TOO_LARGE",
                    {"source_id": source_id, "line": start_line + idx, "max_bytes": max_bytes},
                )
            if selected and used + b > max_bytes:
                break
            selected.append(ln)
            used += b

        end_line = start_line + len(selected) - 1
        next_line = (end_line + 1) if end_line < total_lines else None
        return ToolResult(
            True,
            "OK",
            {
                "source_id": source_id,
                "start_line": start_line,
                "end_line": end_line,
                "total_lines": total_lines,
                "content": "\n".join(selected),
                "next_line": next_line,
            },
        )

    def _dispatch_run_command(self, args: Json) -> ToolResult:
        recipe = args["recipe"]
        timeout_seconds = args["timeout_seconds"]
        if self._runner is None:
            return ToolResult(
                False,
                "RUNTIME_MISSING",
                {"recipe": recipe, "message": "Command runner is unavailable."},
            )
        res = self._runner.run(recipe, timeout_seconds)
        self._record_command(res)
        if (
            res.evidence_id
            and res.exit_code == 0
            and not (res.skipped or res.timed_out or res.cancelled)
        ):
            self._plan.register_evidence(res.evidence_id)

        payload = {
            "recipe": res.recipe,
            "argv": res.argv_display,
            "exit_code": res.exit_code,
            "duration_ms": res.duration_ms,
            "stdout_tail": res.stdout_tail,
            "stderr_tail": res.stderr_tail,
            "timed_out": res.timed_out,
            "cancelled": res.cancelled,
            "skipped": res.skipped,
            "workspace_hash": res.workspace_hash,
            "evidence_id": res.evidence_id,
        }
        if res.cancelled:
            raise Cancelled("CANCELLED", "Command cancelled by user.")
        if res.skipped:
            payload["message"] = _last_nonempty_tail_line(
                res.stderr_tail,
                res.stdout_tail,
                f"Command {res.recipe} was skipped or denied.",
            )
            return ToolResult(False, "EXEC_DENIED", payload)
        if res.timed_out:
            payload["message"] = _last_nonempty_tail_line(
                res.stderr_tail,
                res.stdout_tail,
                f"Command {res.recipe} timed out.",
            )
            return ToolResult(False, "EXEC_TIMEOUT", payload)
        if res.exit_code != 0:
            payload["message"] = _last_nonempty_tail_line(
                res.stderr_tail,
                res.stdout_tail,
                f"Command {res.recipe} failed with exit code {res.exit_code}.",
            )
            return ToolResult(False, "TEST_FAILED", payload)
        return ToolResult(True, "OK", payload)

    def _execute_validated(self, name: str, args: Json, phase: Phase) -> ToolResult:
        if name == "read_architecture":
            return self._dispatch_read_architecture(args)
        if name == "read_source":
            return self._dispatch_read_source(args)
        if name == "list_dir":
            return list_dir(
                self._workspace,
                args["path"],
                args["depth"],
                args["offset"],
                args["limit"],
            )
        if name == "read_file":
            return read_file(
                self._workspace,
                args["path"],
                args["start_line"],
                args["max_lines"],
            )
        if name == "write_file":
            return write_file(
                self._workspace,
                args["path"],
                args["content"],
                args.get("expected_sha256"),
            )
        if name == "edit_file":
            return edit_file(
                self._workspace,
                args["path"],
                args["old"],
                args["new"],
                args["expected_sha256"],
            )
        if name == "submit_plan":
            stored = self._plan.replace(args["plan"], args["expected_revision"])
            data: Json = {"revision": stored["revision"]}
            if self._provider != "deepseek":
                data["next_step"] = (
                    f"Plan accepted (revision {stored['revision']}). "
                    "Now call finish_phase alone with "
                    '{"phase":"PLAN","summary":"<one line>","blockers":[]}. '
                    "Do not call submit_plan again."
                )
            return ToolResult(True, "OK", data)
        if name == "update_todo":
            updated = self._plan.update_todo(
                args["todo_id"],
                args["status"],
                args["evidence"],
                args["expected_revision"],
            )
            return ToolResult(True, "OK", updated)
        if name == "run_command":
            return self._dispatch_run_command(args)
        if name == "finish_phase":
            if args["phase"] != phase.value:
                return ToolResult(
                    False,
                    "PHASE_DENIED",
                    {"message": (f"finish_phase requested {args['phase']} during {phase.value}.")},
                )
            self._completion_candidate = {
                "phase": args["phase"],
                "summary": args["summary"],
                "blockers": list(args["blockers"]),
            }
            return ToolResult(
                True,
                "OK",
                {"recorded": True, "phase": args["phase"]},
            )
        return ToolResult(False, "UNKNOWN_TOOL", {"message": f"Unhandled tool: {name!r}"})

    def dispatch(self, call: ToolCall, phase: Phase) -> ToolResult:
        """Validate and execute a single tool call, returning structured ToolResult."""
        check_cancel(self._cancel)
        if self._budget is not None:
            self._budget.charge_tool()

        try:
            args, coercion_notes = self._parse_and_validate(call, phase)
            result = self._execute_validated(call.name, args, phase)
            if coercion_notes and result.ok:
                result.data["coerced"] = coercion_notes
            return result
        except (BudgetError, Cancelled):
            raise
        except AgentError as exc:
            data: Json = {"message": exc.message}
            if exc.details:
                data.update(exc.details)
            return ToolResult(False, exc.code, data)
        except Exception as exc:
            return ToolResult(False, "TOOL_ERROR", {"message": f"Tool execution error: {exc}"})
