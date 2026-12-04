"""Tests for PlanStore validation, DAG invariants, revisions, and requirement coverage."""

from __future__ import annotations

import copy
from pathlib import Path

import pytest

from agent_app.errors import PolicyError
from agent_app.plan import PlanStore
from agent_app.preprocess import preprocess
from agent_app.workspace import Workspace


def _valid_plan_for_tiny() -> dict:
    return {
        "project_name": "tiny-inventory",
        "stack": "python",
        "rationale": "Simple Python + SQLite service.",
        "manifest_path": "requirements.txt",
        "files": [
            {"path": "README.md", "purpose": "Docs", "requirement_ids": ["FR-1"]},
            {"path": "Dockerfile", "purpose": "Container", "requirement_ids": ["ASR-1"]},
            {"path": "requirements.txt", "purpose": "Deps", "requirement_ids": ["FR-1"]},
            {"path": "app.py", "purpose": "Service", "requirement_ids": ["FR-1", "ASR-1"]},
            {"path": "tests/test_app.py", "purpose": "Tests", "requirement_ids": ["FR-1", "ASR-1"]},
            {
                "path": "docs/traceability.csv",
                "purpose": "Traceability",
                "requirement_ids": ["FR-1", "ASR-1"],
            },
            {
                "path": "docs/architecture-decisions.md",
                "purpose": "Decisions",
                "requirement_ids": ["ASR-1"],
            },
        ],
        "requirements": [
            {
                "id": "FR-1",
                "status": "implement",
                "paths": ["app.py"],
                "test_ids": ["T-1"],
                "rationale": "Core CRUD",
            },
            {
                "id": "ASR-1",
                "status": "implement",
                "paths": ["app.py"],
                "test_ids": ["T-1"],
                "rationale": "SQLite persistence",
            },
        ],
        "decisions": [
            {
                "id": "DEC-1",
                "decision": "Use SQLite",
                "source_refs": [{"source_id": "documentation", "start_line": 1, "end_line": 5}],
                "alternative": "Postgres",
                "impact": "Local persistence",
            }
        ],
        "tests": [
            {"id": "T-1", "description": "CRUD and persistence", "paths": ["tests/test_app.py"]}
        ],
        "todos": [
            {
                "id": "TODO-1",
                "description": "Write app and docs",
                "depends_on": [],
                "status": "pending",
                "evidence": [],
            },
            {
                "id": "TODO-2",
                "description": "Write tests",
                "depends_on": ["TODO-1"],
                "status": "pending",
                "evidence": [],
            },
        ],
        "verification_recipes": ["PY_INSTALL", "PY_TEST"],
    }


def test_plan_store_valid_flow_and_evidence(
    tmp_path: Path, tiny_fixture_paths: tuple[Path, Path]
) -> None:
    doc_p, view_p = tiny_fixture_paths
    arch = preprocess(doc_p.read_text(encoding="utf-8"), view_p.read_text(encoding="utf-8"))
    ws = Workspace.create(tmp_path)
    store = PlanStore(ws, arch)

    stored = store.replace(_valid_plan_for_tiny(), expected_revision=0)
    assert stored["revision"] == 1
    assert (ws.meta / "plan.json").is_file()
    assert store.validate_plan_ready() == []
    assert len(store.validate_complete()) == 2

    # Stale revision rejected
    with pytest.raises(PolicyError) as exc_stale:
        store.replace(_valid_plan_for_tiny(), expected_revision=0)
    assert exc_stale.value.code == "PLAN_STALE"

    # Cannot mark TODO-2 done before TODO-1
    ws.atomic_write("app.py", "print('ok')\n", create_only=True)
    ws.atomic_write("tests/test_app.py", "def test_ok(): assert True\n", create_only=True)
    with pytest.raises(PolicyError):
        store.update_todo("TODO-2", "done", ["tests/test_app.py"], expected_revision=1)

    # Cannot mark TODO-1 done without real file or host evidence
    with pytest.raises(PolicyError):
        store.update_todo("TODO-1", "done", ["missing.py"], expected_revision=1)

    u1 = store.update_todo("TODO-1", "done", ["app.py"], expected_revision=1)
    assert u1["revision"] == 2
    u2 = store.update_todo("TODO-2", "done", ["tests/test_app.py"], expected_revision=2)
    assert u2["revision"] == 3
    assert store.validate_complete() == []


def test_plan_store_rejects_missing_req_cycles_fabricated_done_and_mandatory_missing(
    tmp_path: Path, tiny_fixture_paths: tuple[Path, Path]
) -> None:
    doc_p, view_p = tiny_fixture_paths
    arch = preprocess(doc_p.read_text(encoding="utf-8"), view_p.read_text(encoding="utf-8"))
    ws = Workspace.create(tmp_path)
    store = PlanStore(ws, arch)

    # Missing explicit requirement ASR-1
    p1 = _valid_plan_for_tiny()
    p1["requirements"] = [p1["requirements"][0]]
    p1["files"] = [
        {**f, "requirement_ids": ["FR-1"]} for f in p1["files"]
    ]
    with pytest.raises(PolicyError) as exc1:
        store.replace(p1, 0)
    assert exc1.value.code == "PLAN_INVALID"

    # Cycle in todos
    p2 = _valid_plan_for_tiny()
    p2["todos"][0]["depends_on"] = ["TODO-2"]
    with pytest.raises(PolicyError) as exc2:
        store.replace(p2, 0)
    assert exc2.value.code == "PLAN_INVALID"

    # Fabricated done on initial plan
    p3 = _valid_plan_for_tiny()
    p3["todos"][0]["status"] = "done"
    with pytest.raises(PolicyError) as exc3:
        store.replace(p3, 0)
    assert exc3.value.code == "PLAN_INVALID"

    # Missing mandatory Dockerfile
    p4 = _valid_plan_for_tiny()
    p4["files"] = [f for f in p4["files"] if f["path"] != "Dockerfile"]
    with pytest.raises(PolicyError) as exc4:
        store.replace(p4, 0)
    assert exc4.value.code == "PLAN_INVALID"

    # Host evidence ID accepted on update_todo after registration
    store.replace(copy.deepcopy(_valid_plan_for_tiny()), 0)
    store.register_evidence("CMD-001")
    ws.atomic_write("app.py", "x = 1\n", create_only=True)
    store.update_todo("TODO-1", "done", ["app.py"], 1)
    res = store.update_todo("TODO-2", "done", ["CMD-001"], 2)
    assert res["todo"]["evidence"] == ["CMD-001"]
