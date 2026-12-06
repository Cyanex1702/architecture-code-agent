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
    p1["files"] = [{**f, "requirement_ids": ["FR-1"]} for f in p1["files"]]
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


def test_plan_store_additional_invariants(
    tmp_path: Path, tiny_fixture_paths: tuple[Path, Path]
) -> None:
    doc_p, view_p = tiny_fixture_paths
    arch = preprocess(doc_p.read_text(encoding="utf-8"), view_p.read_text(encoding="utf-8"))
    ws = Workspace.create(tmp_path)
    store = PlanStore(ws, arch)

    # Self-dependency rejected
    p_self = _valid_plan_for_tiny()
    p_self["todos"][0]["depends_on"] = ["TODO-1"]
    with pytest.raises(PolicyError):
        store.replace(p_self, 0)

    # Duplicate todo ID rejected
    p_dup_todo = _valid_plan_for_tiny()
    p_dup_todo["todos"].append(dict(p_dup_todo["todos"][0]))
    with pytest.raises(PolicyError):
        store.replace(p_dup_todo, 0)

    # Undeclared test path rejected
    p_bad_test = _valid_plan_for_tiny()
    p_bad_test["tests"][0]["paths"] = ["tests/undeclared.py"]
    with pytest.raises(PolicyError):
        store.replace(p_bad_test, 0)

    # Short defer rationale rejected
    p_defer = _valid_plan_for_tiny()
    p_defer["requirements"][1]["status"] = "defer"
    p_defer["requirements"][1]["rationale"] = "short"
    with pytest.raises(PolicyError):
        store.replace(p_defer, 0)

    # Invalid decision line range rejected
    p_dec = _valid_plan_for_tiny()
    p_dec["decisions"][0]["source_refs"][0]["end_line"] = 999999
    with pytest.raises(PolicyError):
        store.replace(p_dec, 0)

    # update_todo error cases: before plan, stale rev, unknown todo, test execution without CMD
    with pytest.raises(PolicyError):
        store.update_todo("TODO-1", "done", ["app.py"], 0)

    p_cmd_todo = _valid_plan_for_tiny()
    p_cmd_todo["todos"].append(
        {
            "id": "TODO-3",
            "description": "Run tests via pytest",
            "depends_on": ["TODO-2"],
            "status": "pending",
            "evidence": [],
        }
    )
    store.replace(p_cmd_todo, 0)
    ws.atomic_write("app.py", "x = 1\n", create_only=True)
    ws.atomic_write("tests/test_app.py", "def test_x(): assert True\n", create_only=True)
    store.update_todo("TODO-1", "done", ["app.py"], 1)
    store.update_todo("TODO-2", "done", ["tests/test_app.py"], 2)

    with pytest.raises(PolicyError) as exc_stale:
        store.update_todo("TODO-3", "in_progress", [], 1)
    assert exc_stale.value.code == "PLAN_STALE"

    with pytest.raises(PolicyError):
        store.update_todo("UNKNOWN", "done", ["app.py"], 3)

    with pytest.raises(PolicyError):
        store.update_todo("TODO-3", "done", ["tests/test_app.py"], 3)

    # Cannot erase requirement coverage on plan revision
    p_drop = _valid_plan_for_tiny()
    p_drop["requirements"] = [p_drop["requirements"][0]]
    p_drop["files"] = [{**f, "requirement_ids": ["FR-1"]} for f in p_drop["files"]]
    with pytest.raises(PolicyError):
        store.replace(p_drop, 3)


def test_plan_store_extra_validation_paths(
    tmp_path: Path, tiny_fixture_paths: tuple[Path, Path]
) -> None:
    doc_p, view_p = tiny_fixture_paths
    arch = preprocess(doc_p.read_text(encoding="utf-8"), view_p.read_text(encoding="utf-8"))
    ws = Workspace.create(tmp_path)
    store = PlanStore(ws, arch)

    # Duplicate test ID
    p1 = _valid_plan_for_tiny()
    p1["tests"].append(dict(p1["tests"][0]))
    with pytest.raises(PolicyError):
        store.replace(p1, 0)

    # Duplicate requirement ID
    p2 = _valid_plan_for_tiny()
    p2["requirements"].append(dict(p2["requirements"][0]))
    with pytest.raises(PolicyError):
        store.replace(p2, 0)

    # Missing source file (only docs/tests)
    p3 = _valid_plan_for_tiny()
    p3["files"] = [f for f in p3["files"] if f["path"] != "app.py"]
    for r in p3["requirements"]:
        r["paths"] = ["README.md"]
    with pytest.raises(PolicyError):
        store.replace(p3, 0)

    # Colliding path case-insensitively
    p4 = _valid_plan_for_tiny()
    p4["files"].append({"path": "APP.PY", "purpose": "dup", "requirement_ids": ["FR-1"]})
    with pytest.raises(PolicyError):
        store.replace(p4, 0)

    # Unknown req_id on file
    p5 = _valid_plan_for_tiny()
    p5["files"][0]["requirement_ids"] = ["FR-999"]
    with pytest.raises(PolicyError):
        store.replace(p5, 0)


def test_plan_missing_two_mandatory_files_is_deterministic_across_hash_seeds(
    tmp_path: Path, tiny_fixture_paths: tuple[Path, Path]
) -> None:
    import json
    import os
    import subprocess
    import sys

    doc_p, view_p = tiny_fixture_paths
    bad_plan = _valid_plan_for_tiny()
    bad_plan["files"] = [
        f for f in bad_plan["files"] if f["path"] not in {"README.md", "Dockerfile"}
    ]
    plan_json = json.dumps(bad_plan)
    script = (
        "import json, os\n"
        "from pathlib import Path\n"
        "from agent_app.preprocess import preprocess\n"
        "from agent_app.workspace import Workspace\n"
        "from agent_app.plan import PlanStore\n"
        "from agent_app.errors import PolicyError\n"
        f"arch = preprocess(Path(r'{doc_p}').read_text(encoding='utf-8'), "
        f"Path(r'{view_p}').read_text(encoding='utf-8'))\n"
        "seed = os.environ['PYTHONHASHSEED']\n"
        f"ws = Workspace.create(Path(r'{tmp_path}') / f'sub_{{seed}}')\n"
        "st = PlanStore(ws, arch)\n"
        f"p = json.loads({plan_json!r})\n"
        "try:\n"
        "    st.replace(p, 0)\n"
        "except PolicyError as e:\n"
        "    print(e.message)\n"
    )
    outputs = []
    for seed in ("1", "42", "999"):
        env = os.environ.copy()
        env["PYTHONHASHSEED"] = seed
        out = subprocess.check_output(
            [sys.executable, "-"], input=script, env=env, text=True
        ).strip()
        assert "README.md" in out and "Dockerfile" in out
        outputs.append(out)
    assert len(set(outputs)) == 1


def test_plan_collects_bad_path_alongside_missing_mandatory_file(
    tmp_path: Path, tiny_fixture_paths: tuple[Path, Path]
) -> None:
    doc_p, view_p = tiny_fixture_paths
    arch = preprocess(doc_p.read_text(encoding="utf-8"), view_p.read_text(encoding="utf-8"))
    ws = Workspace.create(tmp_path)
    store = PlanStore(ws, arch)

    bad = _valid_plan_for_tiny()
    bad["files"] = [
        {"path": "../evil.py", "purpose": "Bad escape", "requirement_ids": ["FR-1"]},
        *[f for f in bad["files"] if f["path"] != "Dockerfile"],
    ]
    with pytest.raises(PolicyError) as exc:
        store.replace(bad, 0)
    assert exc.value.code == "PLAN_INVALID"
    assert "../evil.py" in exc.value.message
    assert "is not allowed" in exc.value.message
    assert "Dockerfile" in exc.value.message
