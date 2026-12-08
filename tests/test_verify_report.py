"""Tests for Verifier evidence invalidation, artifact checks, and RUN_REPORT.md."""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path

from agent_app.models import RunStatus
from agent_app.plan import PlanStore
from agent_app.preprocess import preprocess
from agent_app.report import build_manifest, write_report
from agent_app.runner import CommandResult, Recipe
from agent_app.verify import Verifier, check_artifacts
from agent_app.workspace import Workspace
from tests.test_plan import _valid_plan_for_tiny


def _populate_valid_project(ws: Workspace) -> dict[str, str]:
    shas = {}
    shas["README.md"] = ws.atomic_write(
        "README.md", "# Tiny\n## Run\npython app.py\n## Test\npytest\n", create_only=True
    )
    shas["Dockerfile"] = ws.atomic_write(
        "Dockerfile", 'FROM python:3.11-slim\nCMD ["python", "app.py"]\n', create_only=True
    )
    shas["requirements.txt"] = ws.atomic_write(
        "requirements.txt", "pytest==9.2.0\n", create_only=True
    )
    shas["app.py"] = ws.atomic_write(
        "app.py", "def add(a: int, b: int) -> int:\n    return a + b\n", create_only=True
    )
    shas["tests/test_app.py"] = ws.atomic_write(
        "tests/test_app.py",
        "from app import add\ndef test_add():\n    assert add(1, 2) == 3\n",
        create_only=True,
    )
    shas["docs/traceability.csv"] = ws.atomic_write(
        "docs/traceability.csv",
        (
            "Requirement ID,Files,Tests\nFR-1,app.py,tests/test_app.py\n"
            "ASR-1,app.py,tests/test_app.py\n"
        ),
        create_only=True,
    )
    shas["docs/architecture-decisions.md"] = ws.atomic_write(
        "docs/architecture-decisions.md", "# Decisions\nUse SQLite.\n", create_only=True
    )
    return shas


def test_artifact_checks_and_verifier_invalidation(
    tmp_path: Path, tiny_fixture_paths: tuple[Path, Path]
) -> None:
    doc_p, view_p = tiny_fixture_paths
    arch = preprocess(doc_p.read_text(encoding="utf-8"), view_p.read_text(encoding="utf-8"))
    ws = Workspace.create(tmp_path)
    store = PlanStore(ws, arch)
    store.replace(_valid_plan_for_tiny(), 0)

    # Missing artifacts detected
    issues_missing = check_artifacts(ws, store.get())
    assert len(issues_missing) >= 7

    shas = _populate_valid_project(ws)
    assert check_artifacts(ws, store.get()) == []

    store.update_todo("TODO-1", "done", ["app.py"], 1)
    store.update_todo("TODO-2", "done", ["tests/test_app.py"], 2)

    verifier = Verifier(ws, store)
    ws_hash = ws.snapshot()["manifest_hash"]
    req_hash = shas["requirements.txt"]

    verifier.record(
        CommandResult(
            recipe=Recipe.PY_INSTALL.value,
            argv_display=["pip", "install"],
            exit_code=0,
            duration_ms=100,
            stdout_tail="Successfully installed pytest",
            stderr_tail="",
            timed_out=False,
            cancelled=False,
            skipped=False,
            workspace_hash=ws_hash,
            evidence_id="CMD-001",
            manifest_file_hash=req_hash,
        )
    )
    # Zero tests / exit code 5 rejected
    verifier.record(
        CommandResult(
            recipe=Recipe.PY_TEST.value,
            argv_display=["pytest", "-q"],
            exit_code=5,
            duration_ms=50,
            stdout_tail="no tests ran",
            stderr_tail="",
            timed_out=False,
            cancelled=False,
            skipped=False,
            workspace_hash=ws_hash,
            evidence_id="CMD-002",
        )
    )
    assert verifier.is_success() is False

    # Passing test with count > 0 succeeds
    verifier.record(
        CommandResult(
            recipe=Recipe.PY_TEST.value,
            argv_display=["pytest", "-q"],
            exit_code=0,
            duration_ms=50,
            stdout_tail="2 passed in 0.03s",
            stderr_tail="",
            timed_out=False,
            cancelled=False,
            skipped=False,
            workspace_hash=ws_hash,
            evidence_id="CMD-003",
        )
    )
    assert verifier.is_success() is True

    # Editing source invalidates test evidence
    ws.atomic_write(
        "app.py", "def add(a, b):\n    return a + b + 0\n", expected_sha256=shas["app.py"]
    )
    ev_after_src = verifier.evaluate()
    assert ev_after_src["test_valid"] is False
    assert ev_after_src["install_valid"] is True
    assert verifier.is_success() is False

    # Editing requirements.txt invalidates install evidence too
    ws.atomic_write(
        "requirements.txt",
        "pytest==9.2.0\nflask==3.0.0\n",
        expected_sha256=shas["requirements.txt"],
    )
    ev_after_req = verifier.evaluate()
    assert ev_after_req["install_valid"] is False

    # Manifest & report generation
    manifest = build_manifest(ws)
    assert "project/" in manifest["tree"]
    report_path = write_report(
        ws,
        RunStatus.PARTIAL,
        "Test invalidated",
        arch,
        store.get(),
        ev_after_req,
        {
            "calls_used": 3,
            "max_calls": 60,
            "estimated_cost_usd": str(Decimal("0.01")),
            "cancelled_unknown_calls": 1,
        },
    )
    assert report_path.is_file()
    report_txt = report_path.read_text(encoding="utf-8")
    assert "PARTIAL" in report_txt
    assert "CMD-003" in report_txt
    assert "cost of 1 cancelled call unknown" in report_txt
    assert (ws.meta / "manifest.json").is_file()
    assert (ws.meta / "verification.json").is_file()


def test_verify_rejects_stub_source_noop_test_and_other_stack(
    tmp_path: Path, tiny_fixture_paths: tuple[Path, Path]
) -> None:
    doc_p, view_p = tiny_fixture_paths
    arch = preprocess(doc_p.read_text(encoding="utf-8"), view_p.read_text(encoding="utf-8"))
    ws = Workspace.create(tmp_path)
    store = PlanStore(ws, arch)
    plan = _valid_plan_for_tiny()
    plan["stack"] = "other"
    plan["verification_recipes"] = []
    store.replace(plan, 0)

    # Stub source, noop test, incomplete README, missing req in traceability
    ws.atomic_write("README.md", "# Just title\n", create_only=True)
    ws.atomic_write("Dockerfile", "FROM scratch\n", create_only=True)
    ws.atomic_write("requirements.txt", "pytest==9.2.0\n", create_only=True)
    ws.atomic_write("app.py", "# TODO implement\npass\n", create_only=True)
    ws.atomic_write("tests/test_app.py", "def test_noop():\n    x = 1\n", create_only=True)
    ws.atomic_write("docs/traceability.csv", "ID\nFR-1\n", create_only=True)
    ws.atomic_write("docs/architecture-decisions.md", "# D\n", create_only=True)

    issues = check_artifacts(ws, store.get())
    codes = {i["code"] for i in issues}
    assert "INCOMPLETE_README" in codes
    assert "STUB_SOURCE" in codes
    assert "NOOP_TEST" in codes
    assert "TRACEABILITY_MISSING" in codes

    # Trivial READMEs containing substrings or prose-only 'run and test' must also be rejected
    from agent_app.verify import _is_complete_readme

    assert _is_complete_readme("How to run and test.") is False
    assert _is_complete_readme("# Tiny\nHow to run and test this service.\n") is False
    assert _is_complete_readme("# Project\nThe latest\npruning\ncontest `echo hi`.\n") is False
    assert _is_complete_readme("# Tiny\nRun: python app.py\nTest: pytest\n") is True
    assert (
        _is_complete_readme("# Service\n\nRun and test:\n```bash\nnpm start\nnpm test\n```\n")
        is True
    )

    verifier = Verifier(ws, store)
    ev = verifier.evaluate()
    assert any("Stack 'other'" in b for b in ev["blocking_reasons"])

    # Node test pass count parsing
    ws2 = Workspace.create(tmp_path)
    store2 = PlanStore(ws2, arch)
    node_plan = _valid_plan_for_tiny()
    node_plan["stack"] = "node"
    node_plan["manifest_path"] = "package.json"
    node_plan["verification_recipes"] = ["NODE_INSTALL", "NODE_TEST"]
    for f in node_plan["files"]:
        if f["path"] == "requirements.txt":
            f["path"] = "package.json"
    store2.replace(node_plan, 0)
    ws2.atomic_write("README.md", "# N\nRun: node\nTest: node --test\n", create_only=True)
    ws2.atomic_write("Dockerfile", "FROM node:20\n", create_only=True)
    p_sha = ws2.atomic_write(
        "package.json", '{"name":"x","scripts":{"test":"node --test"}}', create_only=True
    )
    ws2.atomic_write("app.py", "def ok(): return 1\n", create_only=True)
    ws2.atomic_write("tests/test_app.py", "def test_ok(): assert True\n", create_only=True)
    ws2.atomic_write("docs/traceability.csv", "FR-1,ASR-1\n", create_only=True)
    ws2.atomic_write("docs/architecture-decisions.md", "# D\n", create_only=True)
    store2.update_todo("TODO-1", "done", ["app.py"], 1)
    store2.update_todo("TODO-2", "done", ["tests/test_app.py"], 2)

    v2 = Verifier(ws2, store2)
    h2 = ws2.snapshot()["manifest_hash"]
    v2.record(
        CommandResult(
            Recipe.NODE_INSTALL.value,
            ["npm", "ci"],
            0,
            10,
            "",
            "",
            False,
            False,
            False,
            h2,
            "CMD-1",
            p_sha,
        )
    )
    v2.record(
        CommandResult(
            Recipe.NODE_TEST.value,
            ["npm", "test"],
            0,
            10,
            "# pass 3\n",
            "",
            False,
            False,
            False,
            h2,
            "CMD-2",
        )
    )
    assert v2.is_success() is True


def test_tool_rejections_logged_in_events_and_run_report_with_redaction(
    tmp_path: Path, tiny_fixture_paths: tuple[Path, Path]
) -> None:
    import json
    import threading

    from agent_app.engine import AgentEngine
    from agent_app.models import ModelTurn, RunRequest, Settings, ToolCall, Usage
    from tests.test_engine import _ScriptedRunner

    doc_p, view_p = tiny_fixture_paths
    fake_secret = "sk-planted-leak-9876543210abcdef"
    bad_plan = _valid_plan_for_tiny()
    # Plant fake key inside an invalid requirement_ids reference echoed by PLAN_INVALID
    bad_plan["requirements"] = [bad_plan["requirements"][0]]
    bad_plan["files"][0]["requirement_ids"] = [f"UNKNOWN_{fake_secret}"]

    turns = [
        ModelTurn(
            None,
            [
                ToolCall(
                    id="bad_sp",
                    name="submit_plan",
                    arguments=json.dumps({"expected_revision": 0, "plan": bad_plan}),
                )
            ],
            "tool_calls",
            Usage(20, 10, 0),
        ),
        ModelTurn("no tools 1", [], "stop", Usage(5, 5, 0)),
        ModelTurn("no tools 2", [], "stop", Usage(5, 5, 0)),
    ]

    class _Client:
        def complete(self, _messages, _tools, _max_tokens, _cancel, **_kw):
            return turns.pop(0)

    engine = AgentEngine(
        lambda *_a: _Client(),
        lambda _ev: None,
        lambda _r: False,
        runner_factory=_ScriptedRunner,
    )
    res = engine.run(
        RunRequest(doc_p, view_p, tmp_path, Settings()),
        fake_secret,
        threading.Event(),
    )
    assert res.status == RunStatus.FAILED
    assert res.root is not None

    events_txt = (res.root / ".agent" / "events.jsonl").read_text(encoding="utf-8")
    assert fake_secret not in events_txt
    tool_events = [
        json.loads(line)
        for line in events_txt.splitlines()
        if json.loads(line).get("kind") == "tool_result"
    ]
    assert len(tool_events) == 1
    assert tool_events[0]["data"]["ok"] is False
    assert tool_events[0]["data"]["code"] in ("INVALID_ARGS", "PLAN_INVALID")
    assert tool_events[0]["data"]["message"]

    report_txt = (res.root / "RUN_REPORT.md").read_text(encoding="utf-8")
    assert fake_secret not in report_txt
    assert "## Last tool rejections" in report_txt
    assert "submit_plan" in report_txt


def test_run_report_last_tool_rejections_fills_test_failed_stderr_reason(
    tmp_path: Path, tiny_fixture_paths: tuple[Path, Path]
) -> None:
    import json
    import threading

    from agent_app.models import Phase, ToolCall
    from agent_app.plan import PlanStore
    from agent_app.preprocess import preprocess
    from agent_app.registry import ToolRegistry
    from agent_app.report import write_report
    from agent_app.runner import CommandResult

    doc_p, view_p = tiny_fixture_paths
    doc_text = doc_p.read_text(encoding="utf-8")
    view_text = view_p.read_text(encoding="utf-8")
    arch = preprocess(doc_text, view_text)
    ws = Workspace.create(tmp_path)
    plan_store = PlanStore(ws, arch)

    fake_secret = "sk-planted-stderr-secret-12345678"

    class _FailRunner:
        def run(self, recipe: str, _timeout_seconds: int) -> CommandResult:
            return CommandResult(
                recipe=recipe,
                argv_display=["python", "-m", "pytest"],
                exit_code=1,
                duration_ms=12,
                stdout_tail="",
                stderr_tail=(
                    f"Traceback (most recent call last):\nNo module named pytest ({fake_secret})\n"
                ),
                timed_out=False,
                cancelled=False,
                skipped=False,
                workspace_hash="0" * 64,
                evidence_id="CMD-001",
                manifest_file_hash="0" * 64,
            )

    reg = ToolRegistry(
        workspace=ws,
        architecture=arch,
        sources={"documentation": doc_text, "views": view_text},
        plan=plan_store,
        runner=_FailRunner(),
        budget=None,
        cancel=threading.Event(),
        record_command=lambda _r: None,
    )
    res_cmd = reg.dispatch(
        ToolCall("rc1", "run_command", json.dumps({"recipe": "PY_TEST", "timeout_seconds": 30})),
        Phase.VERIFY,
    )
    assert not res_cmd.ok
    assert res_cmd.code == "TEST_FAILED"
    assert "No module named pytest" in res_cmd.data["message"]

    from agent_app.events import Redactor

    write_report(
        ws,
        RunStatus.PARTIAL,
        "Tests failed.",
        arch,
        plan_store.get(),
        {"commands": [], "blocking_reasons": []},
        {
            "calls_used": 5,
            "max_calls": 60,
            "estimated_cost_usd": "0.01",
            "cancelled_unknown_calls": 0,
        },
        phase_timeline=[],
        redactor=Redactor([fake_secret]),
        tool_rejections=[
            {
                "turn": 8,
                "phase": "VERIFY",
                "tool": "run_command",
                "code": "TEST_FAILED",
                "message": res_cmd.data["message"],
            }
        ],
    )
    report_txt = (ws.root / "RUN_REPORT.md").read_text(encoding="utf-8")
    assert "No module named pytest" in report_txt
    assert fake_secret not in report_txt
    assert "[REDACTED]" in report_txt
