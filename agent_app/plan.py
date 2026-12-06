"""Structured plan persistence, DAG validation, and coverage invariants."""

from __future__ import annotations

import copy
from typing import Any

from jsonschema import Draft202012Validator

from .errors import PolicyError
from .feedback import format_schema_errors, summarize_schema_errors
from .models import Json, utc_now_iso
from .resources import load_schema
from .workspace import Workspace

MANDATORY_FILES = frozenset(
    {
        "README.md",
        "Dockerfile",
        "docs/traceability.csv",
        "docs/architecture-decisions.md",
    }
)


def _submit_plan_subschema() -> Json:
    tools = load_schema("tools")
    assert isinstance(tools, list)
    for item in tools:
        if item.get("function", {}).get("name") == "submit_plan":
            return item["function"]["parameters"]["properties"]["plan"]
    raise RuntimeError("submit_plan schema not found in tools.json")


def _is_test_path(path: str) -> bool:
    low = path.lower()
    name = low.rsplit("/", 1)[-1]
    return (
        low.startswith("tests/")
        or "/tests/" in low
        or name.startswith("test_")
        or ".test." in name
        or ".spec." in name
    )


def _is_doc_or_meta_file(path: str, manifest_path: str) -> bool:
    if path in MANDATORY_FILES or path == manifest_path:
        return True
    low = path.lower()
    return low.startswith("docs/") or low.endswith(".md")


class PlanStore:
    """Host-owned structured plan state with optimistic concurrency and graph/coverage checks."""

    def __init__(self, workspace: Workspace, architecture: Json) -> None:
        self._workspace = workspace
        self._architecture = architecture
        self._plan_schema = _submit_plan_subschema()
        self._validator = Draft202012Validator(self._plan_schema)

        self._explicit_req_ids = [r["id"] for r in architecture.get("requirements", [])]
        self._obs_ids = {o["id"] for o in architecture.get("observations", [])}
        self._source_max_lines = {
            s["id"]: int(s["line_count"]) for s in architecture.get("sources", [])
        }

        self._revision = 0
        self._created_at: str | None = None
        self._updated_at: str | None = None
        self._plan: Json | None = None
        self._history: list[Json] = []
        self._evidence_ids: set[str] = set()

    @property
    def revision(self) -> int:
        return self._revision

    @property
    def history(self) -> list[Json]:
        return copy.deepcopy(self._history)

    def register_evidence(self, evidence_id: str) -> None:
        """Register a host-verified command evidence ID that todos may reference."""
        if evidence_id:
            self._evidence_ids.add(evidence_id)

    def get(self) -> Json:
        """Return the current stored host plan document."""
        return {
            "revision": self._revision,
            "created_at": self._created_at,
            "updated_at": self._updated_at,
            "plan": copy.deepcopy(self._plan),
        }

    def _validate_plan(self, plan: Json, *, is_initial: bool) -> None:
        errors = list(self._validator.iter_errors(plan))
        if errors:
            formatted = format_schema_errors(errors, prefix="plan")
            hint = "Minimal valid call: see the worked example in the system prompt."
            raise PolicyError(
                "PLAN_INVALID",
                summarize_schema_errors(formatted, hint=hint),
                details={"errors": formatted, "example": "submit_plan", "hint": hint},
            )

        issues: list[str] = []
        manifest_path: str = plan["manifest_path"]
        try:
            self._workspace.resolve(manifest_path, write=True)
        except PolicyError as exc:
            issues.append(
                f"File path 'plan.manifest_path' ({manifest_path!r}) is not allowed: {exc.message}"
            )

        # Validate file paths, uniqueness (case-insensitive), and mandatory artifacts
        file_paths: set[str] = set()
        folded_paths: set[str] = set()
        for idx, fentry in enumerate(plan["files"]):
            p = fentry["path"]
            try:
                self._workspace.resolve(p, write=True)
            except PolicyError as exc:
                issues.append(
                    f"File path 'plan.files[{idx}].path' ({p!r}) is not allowed: {exc.message}"
                )
                continue
            fold = p.casefold()
            if fold in folded_paths:
                issues.append(f"Duplicate/colliding planned path: {p!r}")
            folded_paths.add(fold)
            file_paths.add(p)

        missing_mandatory = [req for req in sorted(MANDATORY_FILES) if req not in file_paths]
        if missing_mandatory:
            issues.append(f"Plan missing mandatory files: {', '.join(missing_mandatory)}")
        if manifest_path not in file_paths:
            issues.append(f"Plan manifest_path {manifest_path!r} must be listed in files.")

        has_source = any(
            not _is_test_path(p) and not _is_doc_or_meta_file(p, manifest_path) for p in file_paths
        )
        has_test = any(_is_test_path(p) for p in file_paths)
        if not has_source:
            issues.append("Plan must include at least one source file.")
        if not has_test:
            issues.append("Plan must include at least one test file.")

        # Validate tests
        test_ids: set[str] = set()
        for t_idx, tentry in enumerate(plan["tests"]):
            tid = tentry["id"]
            if tid in test_ids:
                issues.append(f"Duplicate test ID: {tid!r}")
            test_ids.add(tid)
            if not tentry["paths"]:
                issues.append(f"Test {tid!r} must specify at least one path.")
            for p_idx, tp in enumerate(tentry["paths"]):
                try:
                    self._workspace.resolve(tp, write=True)
                except PolicyError as exc:
                    issues.append(
                        f"File path 'plan.tests[{t_idx}].paths[{p_idx}]' ({tp!r}) "
                        f"is not allowed: {exc.message}"
                    )
                    continue
                if tp not in file_paths:
                    issues.append(f"Test {tid!r} references undeclared file path {tp!r}.")

        # Validate requirements coverage
        plan_req_ids: set[str] = set()
        for rentry in plan["requirements"]:
            rid = rentry["id"]
            if rid in plan_req_ids:
                issues.append(f"Duplicate requirement entry: {rid!r}")
            plan_req_ids.add(rid)
            for rp in rentry["paths"]:
                if rp not in file_paths:
                    issues.append(f"Requirement {rid!r} references undeclared path {rp!r}.")
            for rtid in rentry["test_ids"]:
                if rtid not in test_ids:
                    issues.append(f"Requirement {rid!r} references unknown test ID {rtid!r}.")
            if rentry["status"] == "implement" and (not rentry["paths"] or not rentry["test_ids"]):
                issues.append(f"Implemented requirement {rid!r} must reference paths and test_ids.")
            if rentry["status"] == "defer" and len(rentry["rationale"].strip()) < 10:
                issues.append(f"Deferred requirement {rid!r} must include a clear rationale.")

        missing_explicit = [
            eid for eid in sorted(self._explicit_req_ids) if eid not in plan_req_ids
        ]
        if missing_explicit:
            issues.append(
                f"Plan omits explicit requirements {missing_explicit!r}. "
                "Every ID in architecture_index.requirements_ids must appear in plan.requirements."
            )

        if self._plan is not None:
            prev_req_ids = {r["id"] for r in self._plan["requirements"]}
            missing_prev = sorted(prev_req_ids - plan_req_ids)
            if missing_prev:
                issues.append(
                    f"Plan revision cannot erase previously covered requirements: {missing_prev}"
                )

        # Validate file requirement_ids cross-references
        valid_req_or_obs = plan_req_ids | self._obs_ids
        for fentry in plan["files"]:
            for fid in fentry["requirement_ids"]:
                if fid not in valid_req_or_obs:
                    issues.append(
                        f"File {fentry['path']!r} references unknown "
                        f"requirement/observation {fid!r}."
                    )

        # Validate decision source_refs
        for dec in plan["decisions"]:
            for ref in dec["source_refs"]:
                sid = ref["source_id"]
                max_ln = self._source_max_lines.get(sid)
                if max_ln is None:
                    issues.append(f"Decision {dec['id']}: unknown source {sid}")
                elif (
                    ref["start_line"] < 1
                    or ref["end_line"] < ref["start_line"]
                    or ref["end_line"] > max_ln
                ):
                    issues.append(
                        f"Decision {dec['id']}: invalid line range "
                        f"{ref['start_line']}-{ref['end_line']}"
                    )

        # Validate todo DAG and status rules
        todos_by_id: dict[str, Json] = {}
        for todo in plan["todos"]:
            tid = todo["id"]
            if tid in todos_by_id:
                issues.append(f"Duplicate todo ID: {tid!r}")
            todos_by_id[tid] = todo

        if not todos_by_id:
            issues.append("Plan must include at least one todo item.")

        for tid, todo in todos_by_id.items():
            for dep in todo["depends_on"]:
                if dep not in todos_by_id:
                    issues.append(f"Todo {tid!r} depends on unknown todo {dep!r}.")
                if dep == tid:
                    issues.append(f"Todo {tid!r} cannot depend on itself.")
            if is_initial:
                if todo["status"] != "pending" or todo["evidence"]:
                    issues.append(
                        f"Initial plan todo {tid!r} must have status='pending' and empty evidence."
                    )
            elif todo["status"] == "done":
                for dep in todo["depends_on"]:
                    if dep in todos_by_id and todos_by_id[dep]["status"] != "done":
                        issues.append(
                            f"Todo {tid!r} cannot be 'done' while dependency {dep!r} is not 'done'."
                        )
                try:
                    self._validate_evidence_list(tid, todo["evidence"])
                except PolicyError as exc:
                    issues.append(exc.message)

        # Cycle check via 3-color DFS
        state: dict[str, int] = {}  # 0=unvisited, 1=visiting, 2=done

        def visit(node: str) -> None:
            st = state.get(node, 0)
            if st == 1:
                issues.append(f"Cycle detected in todo graph at {node!r}.")
                return
            if st == 2:
                return
            state[node] = 1
            for dep in todos_by_id[node]["depends_on"]:
                if dep in todos_by_id:
                    visit(dep)
            state[node] = 2

        for tid in todos_by_id:
            if state.get(tid, 0) == 0:
                visit(tid)

        unique_issues = list(dict.fromkeys(issues))[:8]
        if unique_issues:
            hint = "Minimal valid call: see the worked example in the system prompt."
            raise PolicyError(
                "PLAN_INVALID",
                "; ".join(unique_issues),
                details={"issues": unique_issues, "example": "submit_plan", "hint": hint},
            )

    def _validate_evidence_list(self, todo_id: str, evidence: list[str]) -> None:
        if not evidence:
            raise PolicyError(
                "PLAN_INVALID", f"Completed todo {todo_id!r} requires non-empty evidence."
            )
        for ev in evidence:
            if ev in self._evidence_ids:
                continue
            target = self._workspace.resolve(ev, write=False)
            if not target.is_file():
                raise PolicyError(
                    "PLAN_INVALID",
                    f"Todo {todo_id!r} evidence {ev!r} is neither an existing project file "
                    "nor a host command evidence ID.",
                )

    def replace(self, plan: Json, expected_revision: int) -> Json:
        """Validate and replace the complete structured plan using optimistic revision."""
        if expected_revision != self._revision:
            raise PolicyError(
                "PLAN_STALE",
                f"Plan revision conflict: expected {expected_revision}, current {self._revision}. "
                f"Use expected_revision={self._revision}.",
            )
        plan_copy = copy.deepcopy(plan)
        self._validate_plan(plan_copy, is_initial=(self._revision == 0))

        now = utc_now_iso()
        if self._created_at is None:
            self._created_at = now
        self._updated_at = now
        self._revision += 1
        self._plan = plan_copy
        doc = self.get()
        self._history.append(copy.deepcopy(doc))
        self._workspace.write_meta("plan.json", doc)
        return doc

    def update_todo(
        self,
        todo_id: str,
        status: str,
        evidence: list[str],
        expected_revision: int,
    ) -> Json:
        """Update one todo status and evidence in current revision."""
        if self._plan is None:
            raise PolicyError("PLAN_INVALID", "No plan exists yet; call submit_plan first.")
        if expected_revision != self._revision:
            raise PolicyError(
                "PLAN_STALE",
                f"Plan revision conflict: expected {expected_revision}, current {self._revision}. "
                f"Use expected_revision={self._revision}.",
            )

        todos_by_id: dict[str, Json] = {t["id"]: t for t in self._plan["todos"]}
        if todo_id not in todos_by_id:
            raise PolicyError("PLAN_INVALID", f"Unknown todo_id: {todo_id!r}")

        target_todo = todos_by_id[todo_id]
        if status == "done":
            for dep in target_todo["depends_on"]:
                if todos_by_id[dep]["status"] != "done":
                    raise PolicyError(
                        "PLAN_INVALID",
                        f"Todo {todo_id!r} cannot be marked done before dependency {dep!r}.",
                    )
            self._validate_evidence_list(todo_id, evidence)
            if "test" in target_todo["description"].lower() and not any(
                ev in self._evidence_ids for ev in evidence
            ):
                # Allow marking test-file creation todo done if files exist,
                # only block explicit verification/execution claims without host evidence
                desc_low = target_todo["description"].lower()
                if any(kw in desc_low for kw in ("run test", "execute test", "verify pass")):
                    raise PolicyError(
                        "PLAN_INVALID",
                        "Cannot mark test execution todo done without a host command evidence ID.",
                    )

        target_todo["status"] = status
        target_todo["evidence"] = list(evidence)
        self._updated_at = utc_now_iso()
        self._revision += 1
        doc = self.get()
        self._history.append(copy.deepcopy(doc))
        self._workspace.write_meta("plan.json", doc)
        return {"revision": self._revision, "todo": copy.deepcopy(target_todo)}

    def validate_plan_ready(self) -> list[str]:
        """Check whether a valid plan exists (for PLAN phase completion gate)."""
        if self._plan is None:
            return ["No structured plan has been submitted via submit_plan."]
        return []

    def validate_complete(self) -> list[str]:
        """Return blocking reasons if plan is missing or any todo is incomplete."""
        if self._plan is None:
            return ["No structured plan exists."]
        blockers: list[str] = []
        for todo in self._plan["todos"]:
            if todo["status"] != "done":
                blockers.append(
                    f"Todo {todo['id']} ({todo['description']}) has status={todo['status']!r}."
                )
        return blockers


def _unused(_x: Any) -> None:  # pragma: no cover
    pass
