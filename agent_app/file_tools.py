"""Constrained workspace file tools with SHA256 optimistic concurrency."""

from __future__ import annotations

import json
import os
import stat
from pathlib import Path

from .errors import PolicyError
from .models import Json, ToolResult
from .workspace import (
    EXCLUDED_SCAN_DIRS,
    EXCLUDED_SCAN_FILES,
    Workspace,
    normalize_lf,
    sha256_bytes,
)

MAX_TOOL_RESULT_BYTES = 24 * 1024  # 24 KiB


def _json_size(obj: Json) -> int:
    return len(json.dumps(obj, ensure_ascii=False).encode("utf-8"))


def list_dir(ws: Workspace, path: str, depth: int, offset: int, limit: int) -> ToolResult:
    """List relative workspace paths in sorted lexicographical order with pagination."""
    base = ws.resolve(path, write=False, allow_root=True)
    if not base.exists():
        return ToolResult(False, "NOT_FOUND", {"message": f"Directory does not exist: {path!r}"})
    if not base.is_dir():
        return ToolResult(False, "INVALID_ARGS", {"message": f"Path is not a directory: {path!r}"})

    entries: list[Json] = []
    base_rel = "" if base == ws.project else base.relative_to(ws.project).as_posix()
    base_depth = 0 if not base_rel else len(base_rel.split("/"))

    for dirpath, dirnames, filenames in os.walk(base, followlinks=False):
        dp = Path(dirpath)
        cur_rel = "" if dp == ws.project else dp.relative_to(ws.project).as_posix()
        cur_depth = 0 if not cur_rel else len(cur_rel.split("/"))
        rel_depth = cur_depth - base_depth

        kept_dirs: list[str] = []
        for dname in sorted(dirnames):
            if dname in EXCLUDED_SCAN_DIRS or dname == ".agent" or dname.endswith(".egg-info"):
                continue
            dpath = dp / dname
            try:
                st = os.lstat(dpath)
            except OSError:
                continue
            if stat.S_ISLNK(st.st_mode) or (getattr(st, "st_file_attributes", 0) & 0x400):
                continue
            d_rel = dpath.relative_to(ws.project).as_posix()
            entries.append({"path": d_rel, "kind": "dir", "size": 0})
            if rel_depth + 1 < depth:
                kept_dirs.append(dname)
        dirnames[:] = kept_dirs

        for fname in sorted(filenames):
            if fname in EXCLUDED_SCAN_FILES or fname.endswith((".pyc", ".pyo")):
                continue
            fpath = dp / fname
            try:
                st = os.lstat(fpath)
            except OSError:
                continue
            if (
                stat.S_ISLNK(st.st_mode)
                or (getattr(st, "st_file_attributes", 0) & 0x400)
                or not stat.S_ISREG(st.st_mode)
            ):
                continue
            f_rel = fpath.relative_to(ws.project).as_posix()
            entries.append({"path": f_rel, "kind": "file", "size": int(st.st_size)})

    entries.sort(key=lambda e: e["path"])
    total = len(entries)
    slice_entries = entries[offset : offset + limit]

    # Enforce 24 KiB result cap while guaranteeing progress when slice is non-empty
    accepted: list[Json] = []
    for item in slice_entries:
        candidate = {
            "entries": [*accepted, item],
            "total": total,
            "offset": offset,
            "next_offset": None,
        }
        if accepted and _json_size(candidate) > MAX_TOOL_RESULT_BYTES:
            break
        accepted.append(item)

    next_offset = (offset + len(accepted)) if (offset + len(accepted)) < total else None
    return ToolResult(
        True,
        "OK",
        {
            "entries": accepted,
            "total": total,
            "offset": offset,
            "next_offset": next_offset,
        },
    )


def read_file(ws: Workspace, path: str, start_line: int, max_lines: int) -> ToolResult:
    """Read UTF-8 text lines from project/ with whole-file SHA256 and byte cap."""
    target = ws.resolve(path, write=False)
    if not target.exists():
        return ToolResult(False, "NOT_FOUND", {"message": f"File does not exist: {path!r}"})
    if not target.is_file():
        return ToolResult(False, "INVALID_ARGS", {"message": f"Path is not a file: {path!r}"})

    raw = target.read_bytes()
    if b"\x00" in raw:
        return ToolResult(False, "PATH_DENIED", {"message": "Binary files cannot be read."})
    try:
        text = raw.decode("utf-8", errors="strict")
    except UnicodeDecodeError:
        return ToolResult(False, "PATH_DENIED", {"message": "File is not valid UTF-8 text."})

    file_sha = sha256_bytes(raw)
    lines = normalize_lf(text).split("\n")
    total_lines = len(lines)
    if start_line > total_lines:
        return ToolResult(
            False,
            "INVALID_ARGS",
            {"message": f"start_line {start_line} exceeds total_lines {total_lines}."},
        )

    selected: list[str] = []
    max_content_bytes = MAX_TOOL_RESULT_BYTES - 1024
    used_bytes = 0
    for idx in range(start_line - 1, min(total_lines, start_line - 1 + max_lines)):
        line = lines[idx]
        line_bytes = len(line.encode("utf-8")) + 1
        if not selected and line_bytes > max_content_bytes:
            return ToolResult(
                False,
                "LINE_TOO_LARGE",
                {
                    "path": path,
                    "line": idx + 1,
                    "line_bytes": line_bytes,
                    "max_bytes": max_content_bytes,
                },
            )
        if selected and used_bytes + line_bytes > max_content_bytes:
            break
        selected.append(line)
        used_bytes += line_bytes

    end_line = start_line + len(selected) - 1
    next_line = (end_line + 1) if end_line < total_lines else None
    return ToolResult(
        True,
        "OK",
        {
            "path": path,
            "start_line": start_line,
            "end_line": end_line,
            "total_lines": total_lines,
            "sha256": file_sha,
            "content": "\n".join(selected),
            "next_line": next_line,
        },
    )


def write_file(
    ws: Workspace,
    path: str,
    content: str,
    expected_sha256: str | None,
) -> ToolResult:
    """Create a new file (expected_sha256=None) or replace an existing file matching hash."""
    new_sha = ws.atomic_write(
        path,
        content,
        expected_sha256=expected_sha256,
        create_only=(expected_sha256 is None),
    )
    byte_count = len(normalize_lf(content).encode("utf-8"))
    return ToolResult(
        True,
        "OK",
        {
            "path": path,
            "sha256": new_sha,
            "bytes": byte_count,
        },
    )


def edit_file(
    ws: Workspace,
    path: str,
    old: str,
    new: str,
    expected_sha256: str,
) -> ToolResult:
    """Replace one exact string occurrence in an existing UTF-8 file matching expected_sha256."""
    if not old:
        raise PolicyError("INVALID_ARGS", "'old' must be non-empty.")
    old_norm = normalize_lf(old)
    new_norm = normalize_lf(new)
    if old_norm == new_norm:
        raise PolicyError("INVALID_ARGS", "'new' must differ from 'old'.")

    target = ws.resolve(path, write=True)
    if not target.exists():
        return ToolResult(False, "NOT_FOUND", {"message": f"File does not exist: {path!r}"})
    if not target.is_file():
        return ToolResult(False, "INVALID_ARGS", {"message": f"Path is not a file: {path!r}"})

    raw = target.read_bytes()
    current_sha = sha256_bytes(raw)
    if current_sha != expected_sha256:
        raise PolicyError(
            "STALE_HASH",
            f"SHA256 mismatch for {path!r}: expected {expected_sha256}, got {current_sha}",
        )
    text = normalize_lf(raw.decode("utf-8", errors="strict"))
    count = text.count(old_norm)
    if count == 0:
        return ToolResult(
            False,
            "AMBIGUOUS_EDIT",
            {"message": f"Target 'old' text not found in {path!r}."},
        )
    if count > 1:
        return ToolResult(
            False,
            "AMBIGUOUS_EDIT",
            {"message": f"Target 'old' text matched {count} times in {path!r}; must match once."},
        )

    updated = text.replace(old_norm, new_norm, 1)
    new_sha = ws.atomic_write(path, updated, expected_sha256=expected_sha256)
    return ToolResult(
        True,
        "OK",
        {
            "path": path,
            "sha256": new_sha,
            "bytes": len(updated.encode("utf-8")),
        },
    )
