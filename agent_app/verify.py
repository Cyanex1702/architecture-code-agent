"""Artifact completeness checks and hash-bound verification evidence tracking."""

from __future__ import annotations

import json
import re
from pathlib import Path

from .models import Json
from .plan import MANDATORY_FILES, PlanStore, _is_doc_or_meta_file, _is_test_path
from .runner import CommandResult, Recipe
from .workspace import Workspace, sha256_bytes

_PYTEST_PASSED_RE = re.compile(r"(\d+)\s+passed\b")
_PYTEST_FAILED_RE = re.compile(r"(\d+)\s+(?:failed|error|errors)\b")
_NODE_PASS_RE = re.compile(r"(?:^|\s)(?:#\s*)?pass\s+(\d+)\b", re.MULTILINE)
_STUB_ONLY_RE = re.compile(r"^\s*(?:pass|\.\.\.|raise\s+NotImplementedError.*|#.*|//.*)?\s*$")


def _parse_test_count(recipe: str, stdout_tail: str, stderr_tail: str) -> int | None:
    combined = f"{stdout_tail}\n{stderr_tail}"
    if recipe == Recipe.PY_TEST.value:
        m = _PYTEST_PASSED_RE.search(combined)
        return int(m.group(1)) if m else None
    if recipe == Recipe.NODE_TEST.value:
        m = _NODE_PASS_RE.search(combined)
        return int(m.group(1)) if m else None
    return None


_README_HEADING_RE = re.compile(r"^\s*#{1,6}\s+\S+", re.MULTILINE)
_README_RUN_WORD_RE = re.compile(r"\b(?:run|running|start|usage|serve|launch)\b", re.IGNORECASE)
_README_TEST_WORD_RE = re.compile(
    r"\b(?:test|tests|testing|pytest|vitest|jest|unittest)\b", re.IGNORECASE
)
_README_COMMAND_RE = re.compile(
    r"```|`[^`\n]+`|(?:^|\s)(?:python3?|py\s+-3|pytest|npm\s+|npx\s+|node\s+|uvicorn|flask|"
    r"gunicorn|docker\s+|cargo\s+|go\s+(?:run|test)|mvn\s+|gradle\s+|\./|\.\\)"
    r"|^\s*(?:run|test)\s*:\s*\S+",
    re.IGNORECASE | re.MULTILINE,
)


def _is_complete_readme(text: str) -> bool:
    """Require a Markdown heading, >=3 lines, whole-word run/test guidance, and commands."""
    non_empty_lines = [ln for ln in text.splitlines() if ln.strip()]
    if len(non_empty_lines) < 3:
        return False
    if not _README_HEADING_RE.search(text):
        return False
    if not _README_RUN_WORD_RE.search(text):
        return False
    if not _README_TEST_WORD_RE.search(text):
        return False
    if not _README_COMMAND_RE.search(text):
        return False
    return True


def _has_real_assertions(path: Path, text: str) -> bool:
    low = path.name.lower()
    if low.endswith(".py"):
        if re.search(r"\bassert\b|pytest\.raises|assertEqual|assertTrue|assertRaises", text):
            return True
        return False
    if low.endswith((".js", ".mjs", ".cjs", ".ts")):
        if re.search(r"\bassert\.|\bexpect\(|\btest\(|\bit\(", text):
            return True
        return False
    return len(text.strip()) > 0


def check_artifacts(workspace: Workspace, plan: Json) -> list[Json]:
    """Verify planned files exist, are non-empty, non-stub, and cover mandatory deliverables."""
    issues: list[Json] = []
    plan_inner = plan.get("plan") if isinstance(plan, dict) else None
    if not isinstance(plan_inner, dict):
        return [{"code": "GATE_FAILED", "path": "", "message": "No approved plan exists."}]

    manifest_path = plan_inner["manifest_path"]
    planned_paths = [f["path"] for f in plan_inner["files"]]

    for req_file in (*sorted(MANDATORY_FILES), manifest_path):
        if req_file not in planned_paths:
            planned_paths.append(req_file)

    source_count = 0
    test_count = 0

    for rel in planned_paths:
        target = workspace.project / rel
        if not target.is_file():
            issues.append(
                {
                    "code": "MISSING_ARTIFACT",
                    "path": rel,
                    "message": f"Planned file {rel!r} does not exist.",
                }
            )
            continue
        raw = target.read_bytes()
        if len(raw) == 0:
            issues.append(
                {
                    "code": "EMPTY_ARTIFACT",
                    "path": rel,
                    "message": f"File {rel!r} is empty.",
                }
            )
            continue
        text = raw.decode("utf-8", errors="replace")

        if rel == "README.md":
            if not _is_complete_readme(text):
                issues.append(
                    {
                        "code": "INCOMPLETE_README",
                        "path": rel,
                        "message": (
                            "README.md must have a Markdown heading, at least 3 non-empty "
                            "lines, whole-word run and test guidance, and concrete runnable "
                            "commands or code blocks."
                        ),
                    }
                )
        elif rel == manifest_path:
            if rel.endswith(".json"):
                try:
                    parsed = json.loads(text)
                    if not isinstance(parsed, dict):
                        raise ValueError("not dict")
                except Exception:
                    issues.append(
                        {
                            "code": "INVALID_MANIFEST",
                            "path": rel,
                            "message": f"{rel} is not a valid JSON object.",
                        }
                    )
        elif rel == "docs/traceability.csv":
            for req in plan_inner.get("requirements", []):
                if req["id"] not in text:
                    issues.append(
                        {
                            "code": "TRACEABILITY_MISSING",
                            "path": rel,
                            "message": f"docs/traceability.csv does not reference {req['id']}.",
                        }
                    )
        elif _is_test_path(rel):
            test_count += 1
            if not _has_real_assertions(target, text):
                issues.append(
                    {
                        "code": "NOOP_TEST",
                        "path": rel,
                        "message": f"Test file {rel!r} contains no real assertions.",
                    }
                )
        elif not _is_doc_or_meta_file(rel, manifest_path):
            source_count += 1
            non_trivial = [
                ln for ln in text.splitlines() if ln.strip() and not _STUB_ONLY_RE.match(ln)
            ]
            if not non_trivial:
                issues.append(
                    {
                        "code": "STUB_SOURCE",
                        "path": rel,
                        "message": f"Source file {rel!r} contains only stubs/placeholders.",
                    }
                )

    if source_count == 0:
        issues.append(
            {
                "code": "MISSING_SOURCE",
                "path": "",
                "message": "Generated project has no non-empty source files.",
            }
        )
    if test_count == 0:
        issues.append(
            {
                "code": "MISSING_TESTS",
                "path": "",
                "message": "Generated project has no test files.",
            }
        )
    return issues


class Verifier:
    """Tracks verification command evidence and invalidates stale results on project edits."""

    def __init__(self, workspace: Workspace, plan: PlanStore) -> None:
        self._workspace = workspace
        self._plan = plan
        self._commands: list[CommandResult] = []
        self._install_manifest_hash: str | None = None
        self._install_evidence_id: str | None = None
        self._test_workspace_hash: str | None = None
        self._test_evidence_id: str | None = None
        self._test_count: int | None = None
        self._install_invalidated = False
        self._test_invalidated = False

    def _current_manifest_file_hash(self) -> str | None:
        plan_inner = (self._plan.get() or {}).get("plan")
        if not isinstance(plan_inner, dict):
            return None
        mpath = self._workspace.project / plan_inner["manifest_path"]
        if not mpath.is_file():
            return None
        return sha256_bytes(mpath.read_bytes())

    def record(self, command: CommandResult) -> None:
        self._commands.append(command)
        if command.skipped or command.timed_out or command.cancelled:
            return
        if command.recipe in (
            Recipe.PY_INSTALL.value,
            Recipe.NODE_INSTALL.value,
            Recipe.NODE_LOCK.value,
        ):
            if command.exit_code == 0:
                self._install_manifest_hash = command.manifest_file_hash
                self._install_evidence_id = command.evidence_id
                self._install_invalidated = False
        elif command.recipe in (Recipe.PY_TEST.value, Recipe.NODE_TEST.value):
            count = _parse_test_count(command.recipe, command.stdout_tail, command.stderr_tail)
            if command.exit_code == 0 and count is not None and count > 0:
                self._test_workspace_hash = command.workspace_hash
                self._test_evidence_id = command.evidence_id
                self._test_count = count
                self._test_invalidated = False
            else:
                self._test_workspace_hash = None
                self._test_evidence_id = None
                self._test_count = count

    def invalidate_if_changed(self) -> None:
        cur_ws_hash = self._workspace.snapshot()["manifest_hash"]
        cur_m_hash = self._current_manifest_file_hash()
        if self._install_manifest_hash is not None and cur_m_hash != self._install_manifest_hash:
            self._install_invalidated = True
            self._install_evidence_id = None
        if self._test_workspace_hash is not None and cur_ws_hash != self._test_workspace_hash:
            self._test_invalidated = True
            self._test_evidence_id = None

    def evaluate(self) -> Json:
        self.invalidate_if_changed()
        plan_doc = self._plan.get()
        plan_inner = plan_doc.get("plan") if isinstance(plan_doc, dict) else None
        cur_ws_hash = self._workspace.snapshot()["manifest_hash"]

        artifact_issues = check_artifacts(self._workspace, plan_doc)
        plan_blockers = self._plan.validate_complete()
        blocking_reasons: list[str] = []

        for issue in artifact_issues:
            blocking_reasons.append(issue["message"])
        blocking_reasons.extend(plan_blockers)

        recipes_required: list[str] = []
        if isinstance(plan_inner, dict):
            recipes_required = list(plan_inner.get("verification_recipes", []))
            if plan_inner.get("stack") == "other":
                blocking_reasons.append(
                    "Stack 'other' has no built-in automated verification runner."
                )

        needs_install = any(
            r in (Recipe.PY_INSTALL.value, Recipe.NODE_INSTALL.value, Recipe.NODE_LOCK.value)
            for r in recipes_required
        )
        needs_test = any(
            r in (Recipe.PY_TEST.value, Recipe.NODE_TEST.value) for r in recipes_required
        )

        if needs_install and self._install_evidence_id is None:
            msg = (
                "Install evidence invalidated by manifest changes; rerun install."
                if self._install_invalidated
                else "Required dependency install recipe has not passed."
            )
            blocking_reasons.append(msg)

        if needs_test and self._test_evidence_id is None:
            msg = (
                "Test evidence invalidated by source/test edits; rerun tests."
                if self._test_invalidated
                else "Required verification test recipe has not passed with >0 tests."
            )
            blocking_reasons.append(msg)

        # Surface skipped/denied/failed commands honestly
        if any(c.skipped for c in self._commands):
            if needs_test and self._test_evidence_id is None:
                blocking_reasons.append("Verification command execution was skipped or denied.")

        # Preserve order while deduplicating
        dedup_reasons = list(dict.fromkeys(blocking_reasons))

        return {
            "schema_version": "1.0",
            "current_manifest_hash": cur_ws_hash,
            "install_valid": (not needs_install) or (self._install_evidence_id is not None),
            "install_evidence_id": self._install_evidence_id,
            "install_invalidated": self._install_invalidated,
            "test_valid": (not needs_test) or (self._test_evidence_id is not None),
            "test_evidence_id": self._test_evidence_id,
            "test_invalidated": self._test_invalidated,
            "test_count": self._test_count,
            "artifact_issues": artifact_issues,
            "plan_blockers": plan_blockers,
            "blocking_reasons": dedup_reasons,
            "commands": [
                {
                    "evidence_id": c.evidence_id,
                    "recipe": c.recipe,
                    "argv": c.argv_display,
                    "exit_code": c.exit_code,
                    "duration_ms": c.duration_ms,
                    "timed_out": c.timed_out,
                    "cancelled": c.cancelled,
                    "skipped": c.skipped,
                    "workspace_hash": c.workspace_hash,
                    "stdout_tail": c.stdout_tail,
                    "stderr_tail": c.stderr_tail,
                }
                for c in self._commands
            ],
        }

    def is_success(self) -> bool:
        ev = self.evaluate()
        return len(ev["blocking_reasons"]) == 0
