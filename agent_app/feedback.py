"""Concise, bounded JSON Schema validation feedback helpers."""

from __future__ import annotations

import json
from collections.abc import Iterable
from typing import Any

from jsonschema import ValidationError
from jsonschema.exceptions import best_match


def short_repr(value: Any, limit: int = 80) -> str:
    """Return a single-line repr truncated cleanly to at most ``limit`` characters."""
    text = " ".join(repr(value).split())
    if len(text) <= limit:
        return text
    if limit <= 3:
        return text[:limit]
    return text[: limit - 3] + "..."


def _json_type_name(value: Any) -> str:
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, int):
        return "integer"
    if isinstance(value, float):
        return "number"
    if isinstance(value, str):
        return "string"
    if isinstance(value, list):
        return "array"
    if isinstance(value, dict):
        return "object"
    return type(value).__name__


def _article_for(noun: str) -> str:
    low = noun.strip().lower()
    if low.startswith("one of "):
        return noun
    if low.startswith(("a", "e", "i", "o", "u")):
        return f"an {noun}"
    return f"a {noun}"


def _describe_schema(subschema: Any) -> str:
    if not isinstance(subschema, dict):
        return "valid value"
    if "enum" in subschema and isinstance(subschema["enum"], list):
        vals = ", ".join(repr(v) for v in subschema["enum"][:6])
        if len(subschema["enum"]) > 6:
            vals += ", ..."
        return f"one of [{vals}]"
    typ = subschema.get("type")
    if typ == "array":
        items = subschema.get("items")
        if isinstance(items, dict) and isinstance(items.get("type"), str):
            return f"array of {items['type']}s"
        return "array"
    if isinstance(typ, str):
        return typ
    return "valid value"


def _format_path(parts: Iterable[Any], prefix: str = "") -> str:
    tokens: list[str] = []
    if prefix:
        tokens.append(prefix)
    for p in parts:
        if isinstance(p, int):
            if tokens:
                tokens[-1] = f"{tokens[-1]}[{p}]"
            else:
                tokens.append(f"[{p}]")
        else:
            tokens.append(str(p))
    return ".".join(tokens)


def _clip_entry(entry: dict[str, str]) -> dict[str, str]:
    out = {
        "path": entry["path"][:120],
        "problem": entry["problem"][:120],
        "expected": entry["expected"][:100],
        "got": entry["got"][:80],
    }
    while len(json.dumps(out, ensure_ascii=False)) >= 295 and len(out["problem"]) > 24:
        out["problem"] = out["problem"][:-10] + "..."
    return out


def format_schema_errors(
    errors: Iterable[ValidationError],
    schema: dict[str, Any] | None = None,
    *,
    max_items: int = 5,
    prefix: str = "",
) -> list[dict[str, str]]:
    """Convert jsonschema errors into deterministic, length-bounded dicts."""
    err_list = sorted(
        errors,
        key=lambda e: ([str(p) for p in e.path], str(e.validator), str(e.message)),
    )
    if not err_list:
        return []

    top = best_match(err_list)
    ordered: list[ValidationError] = []
    if top is not None:
        ordered.append(top)
    for e in err_list:
        if e is not top:
            ordered.append(e)

    formatted: list[dict[str, str]] = []
    seen_keys: set[tuple[str, str]] = set()
    seen_paths: set[str] = set()
    _ = schema  # schema available on err.schema directly

    for err in ordered:
        if len(formatted) >= max_items:
            break
        base_path = _format_path(err.path, prefix=prefix)

        if err.validator == "required" and isinstance(err.instance, dict):
            req_list = err.validator_value if isinstance(err.validator_value, list) else []
            props = err.schema.get("properties", {}) if isinstance(err.schema, dict) else {}
            missing_keys = sorted(str(k) for k in req_list if k not in err.instance)
            if not missing_keys:
                missing_keys = [""]
            for mkey in missing_keys:
                if len(formatted) >= max_items:
                    break
                full_path = f"{base_path}.{mkey}" if (base_path and mkey) else (mkey or base_path)
                sig = (full_path or "<root>", "missing required field")
                if sig in seen_keys:
                    continue
                seen_keys.add(sig)
                if full_path:
                    seen_paths.add(full_path)
                prop_schema = props.get(mkey, {}) if isinstance(props, dict) else {}
                formatted.append(
                    _clip_entry(
                        {
                            "path": full_path or "<root>",
                            "problem": "missing required field",
                            "expected": _describe_schema(prop_schema),
                            "got": "<absent>",
                        }
                    )
                )
            continue

        path_label = base_path or "<root>"
        if err.validator == "type":
            exp_desc = _describe_schema(err.schema if isinstance(err.schema, dict) else {})
            if exp_desc == "valid value" and isinstance(err.validator_value, str):
                exp_desc = err.validator_value
            got_type = _json_type_name(err.instance)
            problem = f"{path_label} must be {_article_for(exp_desc)}, got {got_type}"
            expected = exp_desc
            got = short_repr(err.instance, 80)
        elif err.validator == "additionalProperties" and isinstance(err.instance, dict):
            props = err.schema.get("properties", {}) if isinstance(err.schema, dict) else {}
            extras = sorted(str(k) for k in err.instance if k not in props)
            problem = f"unexpected field(s): {', '.join(extras[:4]) or 'unknown'}"
            expected = "only declared properties"
            got = short_repr(extras[:4], 80)
        elif err.validator == "enum":
            allowed = err.validator_value
            expected = _describe_schema({"enum": allowed})
            problem = f"invalid value at {path_label}"
            got = short_repr(err.instance, 80)
        else:
            expected = _describe_schema(err.schema if isinstance(err.schema, dict) else {})
            if expected == "valid value":
                expected = f"{err.validator}: {short_repr(err.validator_value, 40)}"
            raw_msg = str(err.message)
            # Strip raw instance dump if long
            if len(raw_msg) > 90:
                raw_msg = (
                    f"failed {err.validator} constraint ({short_repr(err.validator_value, 40)})"
                )
            problem = raw_msg
            got = short_repr(err.instance, 80)

        sig = (path_label, problem)
        if sig in seen_keys:
            continue
        if path_label != "<root>" and path_label in seen_paths:
            continue
        seen_keys.add(sig)
        if path_label != "<root>":
            seen_paths.add(path_label)
        formatted.append(
            _clip_entry(
                {
                    "path": path_label,
                    "problem": problem,
                    "expected": expected,
                    "got": got,
                }
            )
        )

    return formatted


def summarize_schema_errors(
    formatted: list[dict[str, str]],
    *,
    hint: str = "",
    max_len: int = 380,
) -> str:
    """Build a short human-readable summary string (<= max_len chars)."""
    if not formatted:
        return "Arguments failed schema validation."
    parts: list[str] = []
    for item in formatted[:3]:
        p = item["path"]
        prob = item["problem"]
        if prob.startswith(f"{p} "):
            parts.append(prob)
        else:
            parts.append(f"{p}: {prob}")
    if len(formatted) > 3:
        parts.append(f"(+{len(formatted) - 3} more)")
    text = "; ".join(parts)
    if hint:
        candidate = f"{text}. {hint}"
        if len(candidate) <= max_len:
            text = candidate
    if len(text) > max_len:
        text = text[: max_len - 3] + "..."
    return text
