"""Tolerant argument normalization strictly for non-DeepSeek providers."""

from __future__ import annotations

import copy
import json

from .models import Json

_SUBMIT_PLAN_ARGS_KEYS = frozenset({"expected_revision", "plan"})
_PLAN_KEYS = frozenset(
    {
        "project_name",
        "stack",
        "rationale",
        "manifest_path",
        "files",
        "requirements",
        "decisions",
        "tests",
        "todos",
        "verification_recipes",
    }
)
_FILE_KEYS = frozenset({"path", "purpose", "requirement_ids"})
_REQ_KEYS = frozenset({"id", "status", "paths", "test_ids", "rationale"})
_DECISION_KEYS = frozenset({"id", "decision", "source_refs", "alternative", "impact"})
_TEST_KEYS = frozenset({"id", "description", "paths"})
_TODO_KEYS = frozenset({"id", "description", "depends_on", "status", "evidence"})

_REQ_STATUS_SYNONYMS = {
    "implemented": "implement",
    "deferred": "defer",
}


def _drop_unknown_keys(
    obj: Json,
    allowed: frozenset[str],
    required: frozenset[str],
    prefix: str,
    notes: list[str],
) -> None:
    """Drop extra keys only when all declared required fields are present."""
    if not required.issubset(obj.keys()):
        return
    extras = sorted(k for k in obj if k not in allowed)
    if not extras:
        return
    for key in extras:
        del obj[key]
    notes.append(f"{prefix}: dropped unknown key(s) {', '.join(extras)}")


def _coerce_revision(args: Json, current_revision: int, notes: list[str]) -> None:
    if "expected_revision" not in args or args["expected_revision"] is None:
        args["expected_revision"] = current_revision
        notes.append(f"expected_revision: defaulted to {current_revision}")
        return
    rev = args["expected_revision"]
    if isinstance(rev, str) and rev.strip().isdigit():
        args["expected_revision"] = int(rev.strip())
        notes.append(f"expected_revision: parsed int from string {rev!r}")


def _normalize_submit_plan(args: Json, plan_revision: int, notes: list[str]) -> None:
    _coerce_revision(args, plan_revision, notes)
    plan_raw = args.get("plan")
    if isinstance(plan_raw, str):
        try:
            parsed_plan = json.loads(plan_raw)
        except ValueError:
            parsed_plan = None
        if isinstance(parsed_plan, dict):
            args["plan"] = parsed_plan
            notes.append("plan: parsed from string")

    plan = args.get("plan")
    if not isinstance(plan, dict):
        return

    stack = plan.get("stack")
    if isinstance(stack, str) and stack != stack.lower():
        plan["stack"] = stack.lower()
        notes.append(f"plan.stack: lowercased to {plan['stack']!r}")

    files = plan.get("files")
    if isinstance(files, list):
        for idx, item in enumerate(files):
            if not isinstance(item, dict):
                continue
            if "requirement_ids" not in item:
                item["requirement_ids"] = []
                notes.append(f"plan.files[{idx}].requirement_ids: defaulted to []")
            _drop_unknown_keys(item, _FILE_KEYS, _FILE_KEYS, f"plan.files[{idx}]", notes)

    reqs = plan.get("requirements")
    if isinstance(reqs, list):
        for idx, item in enumerate(reqs):
            if not isinstance(item, dict):
                continue
            if "paths" not in item:
                item["paths"] = []
                notes.append(f"plan.requirements[{idx}].paths: defaulted to []")
            if "test_ids" not in item:
                item["test_ids"] = []
                notes.append(f"plan.requirements[{idx}].test_ids: defaulted to []")
            st = item.get("status")
            if isinstance(st, str):
                low = st.lower()
                mapped = _REQ_STATUS_SYNONYMS.get(low, low)
                if mapped != st:
                    item["status"] = mapped
                    notes.append(f"plan.requirements[{idx}].status: normalized to {mapped!r}")
            _drop_unknown_keys(item, _REQ_KEYS, _REQ_KEYS, f"plan.requirements[{idx}]", notes)

    decisions = plan.get("decisions")
    if isinstance(decisions, list):
        for idx, item in enumerate(decisions):
            if not isinstance(item, dict):
                continue
            if "alternative" not in item:
                item["alternative"] = ""
                notes.append(f"plan.decisions[{idx}].alternative: defaulted to ''")
            _drop_unknown_keys(
                item, _DECISION_KEYS, _DECISION_KEYS, f"plan.decisions[{idx}]", notes
            )

    tests = plan.get("tests")
    if isinstance(tests, list):
        for idx, item in enumerate(tests):
            if not isinstance(item, dict):
                continue
            _drop_unknown_keys(item, _TEST_KEYS, _TEST_KEYS, f"plan.tests[{idx}]", notes)

    todos = plan.get("todos")
    if isinstance(todos, list):
        for idx, item in enumerate(todos):
            if not isinstance(item, dict):
                continue
            if "depends_on" not in item:
                item["depends_on"] = []
                notes.append(f"plan.todos[{idx}].depends_on: defaulted to []")
            if "evidence" not in item:
                item["evidence"] = []
                notes.append(f"plan.todos[{idx}].evidence: defaulted to []")
            st = item.get("status")
            if isinstance(st, str) and st != st.lower():
                item["status"] = st.lower()
                notes.append(f"plan.todos[{idx}].status: lowercased to {item['status']!r}")
            if plan_revision == 0:
                if item.get("status") != "pending":
                    item["status"] = "pending"
                    notes.append(f"plan.todos[{idx}].status: forced to 'pending'")
                if item.get("evidence") != []:
                    item["evidence"] = []
                    notes.append(f"plan.todos[{idx}].evidence: reset to []")
            _drop_unknown_keys(item, _TODO_KEYS, _TODO_KEYS, f"plan.todos[{idx}]", notes)

    _drop_unknown_keys(plan, _PLAN_KEYS, _PLAN_KEYS, "plan", notes)
    _drop_unknown_keys(args, _SUBMIT_PLAN_ARGS_KEYS, _SUBMIT_PLAN_ARGS_KEYS, "args", notes)


def normalize_tool_args(
    name: str,
    args: Json,
    provider: str,
    plan_revision: int,
) -> tuple[Json, list[str]]:
    """Apply safe argument coercions strictly for non-DeepSeek providers."""
    if provider == "deepseek" or not isinstance(args, dict):
        return args, []

    normalized = copy.deepcopy(args)
    notes: list[str] = []

    if name == "submit_plan":
        _normalize_submit_plan(normalized, plan_revision, notes)
    elif name == "read_architecture":
        if "offset" not in normalized or normalized["offset"] is None:
            normalized["offset"] = 0
            notes.append("offset: defaulted to 0")
        if "limit" not in normalized or normalized["limit"] is None:
            normalized["limit"] = 5
            notes.append("limit: defaulted to 5")
    elif name == "write_file":
        sha = normalized.get("expected_sha256")
        if isinstance(sha, str) and sha.strip().lower() in {"", "null", "none"}:
            normalized["expected_sha256"] = None
            notes.append(f"expected_sha256: coerced {sha!r} to null")
    elif name == "update_todo":
        _coerce_revision(normalized, plan_revision, notes)
        st = normalized.get("status")
        if isinstance(st, str) and st != st.lower():
            normalized["status"] = st.lower()
            notes.append(f"status: lowercased to {normalized['status']!r}")
        if "evidence" not in normalized:
            normalized["evidence"] = []
            notes.append("evidence: defaulted to []")
    elif name == "finish_phase":
        if "blockers" not in normalized:
            normalized["blockers"] = []
            notes.append("blockers: defaulted to []")
        _drop_unknown_keys(
            normalized,
            frozenset({"phase", "summary", "blockers"}),
            frozenset({"phase", "summary", "blockers"}),
            "args",
            notes,
        )

    return normalized, notes
