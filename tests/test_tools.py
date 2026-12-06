"""Tests for file tools, schema validation, phase gating, and ToolRegistry dispatch."""

from __future__ import annotations

import copy
import json
import threading
from pathlib import Path

from agent_app.file_tools import edit_file, list_dir, read_file, write_file
from agent_app.models import Phase, ToolCall
from agent_app.plan import PlanStore
from agent_app.preprocess import preprocess
from agent_app.registry import ToolRegistry
from agent_app.workspace import Workspace
from tests.test_plan import _valid_plan_for_tiny


class _FakeBudget:
    def __init__(self) -> None:
        self.tool_calls = 0

    def charge_tool(self) -> None:
        self.tool_calls += 1


def _make_registry(tmp_path: Path, tiny_fixture_paths: tuple[Path, Path]):
    doc_p, view_p = tiny_fixture_paths
    doc_text = doc_p.read_text(encoding="utf-8")
    view_text = view_p.read_text(encoding="utf-8")
    arch = preprocess(doc_text, view_text)
    ws = Workspace.create(tmp_path)
    plan = PlanStore(ws, arch)
    budget = _FakeBudget()
    cancel = threading.Event()
    recorded: list[object] = []
    reg = ToolRegistry(
        workspace=ws,
        architecture=arch,
        sources={"documentation": doc_text, "views": view_text},
        plan=plan,
        runner=None,
        budget=budget,
        cancel=cancel,
        record_command=recorded.append,
    )
    return ws, reg, budget


def test_file_tools_write_read_edit_list_pagination(tmp_path: Path) -> None:
    ws = Workspace.create(tmp_path)
    r1 = write_file(ws, "src/a.py", "line1\nline2\nline3\n", None)
    assert r1.ok
    sha1 = r1.data["sha256"]

    write_file(ws, "src/b.py", "x = 1\n", None)
    write_file(ws, "README.md", "# Readme\n", None)

    # list_dir sorted + paginated
    p1 = list_dir(ws, ".", depth=3, offset=0, limit=2)
    assert p1.ok
    assert [e["path"] for e in p1.data["entries"]] == ["README.md", "src"]
    assert p1.data["next_offset"] == 2
    p2 = list_dir(ws, ".", depth=3, offset=2, limit=10)
    assert [e["path"] for e in p2.data["entries"]] == ["src/a.py", "src/b.py"]
    assert p2.data["next_offset"] is None

    # read_file truncation & next_line
    rf = read_file(ws, "src/a.py", start_line=1, max_lines=2)
    assert rf.ok
    assert rf.data["content"] == "line1\nline2"
    assert rf.data["next_line"] == 3
    assert rf.data["sha256"] == sha1

    # edit_file exact match and stale hash
    ed = edit_file(ws, "src/a.py", "line2", "LINE_TWO", sha1)
    assert ed.ok
    assert ed.data["sha256"] != sha1

    # Ambiguous match (0 occurrences)
    ed_missing = edit_file(ws, "src/a.py", "not_present", "x", ed.data["sha256"])
    assert not ed_missing.ok
    assert ed_missing.code == "AMBIGUOUS_EDIT"

    # Oversize single line -> LINE_TOO_LARGE
    write_file(ws, "long.txt", "a" * 30_000, None)
    rf_long = read_file(ws, "long.txt", start_line=1, max_lines=10)
    assert not rf_long.ok
    assert rf_long.code == "LINE_TOO_LARGE"


def test_registry_phase_gating_and_strict_json_validation(
    tmp_path: Path, tiny_fixture_paths: tuple[Path, Path]
) -> None:
    _ws, reg, budget = _make_registry(tmp_path, tiny_fixture_paths)

    plan_tools = {s["function"]["name"] for s in reg.schemas(Phase.PLAN)}
    assert "write_file" not in plan_tools
    assert "run_command" not in plan_tools
    assert "submit_plan" in plan_tools

    gen_tools = {s["function"]["name"] for s in reg.schemas(Phase.GENERATE)}
    assert "write_file" in gen_tools
    assert "submit_plan" not in gen_tools
    assert "run_command" not in gen_tools

    ver_tools = {s["function"]["name"] for s in reg.schemas(Phase.VERIFY)}
    assert "run_command" in ver_tools
    assert "submit_plan" not in ver_tools

    # Phase denied
    res_denied = reg.dispatch(
        ToolCall(
            id="c1",
            name="write_file",
            arguments=json.dumps({"path": "a.py", "content": "x", "expected_sha256": None}),
        ),
        Phase.PLAN,
    )
    assert not res_denied.ok
    assert res_denied.code == "PHASE_DENIED"

    # Unknown tool
    res_unk = reg.dispatch(ToolCall(id="c2", name="exec_shell", arguments="{}"), Phase.VERIFY)
    assert not res_unk.ok
    assert res_unk.code == "UNKNOWN_TOOL"

    # Duplicate JSON keys rejected
    res_dup = reg.dispatch(
        ToolCall(
            id="c3",
            name="read_source",
            arguments='{"source_id":"documentation","source_id":"views","start_line":1,"max_lines":5}',
        ),
        Phase.PLAN,
    )
    assert not res_dup.ok
    assert res_dup.code == "INVALID_ARGS"

    # NaN rejected
    res_nan = reg.dispatch(
        ToolCall(
            id="c4",
            name="read_source",
            arguments='{"source_id":"documentation","start_line":NaN,"max_lines":5}',
        ),
        Phase.PLAN,
    )
    assert not res_nan.ok
    assert res_nan.code == "INVALID_ARGS"

    # Extra keys rejected
    res_extra = reg.dispatch(
        ToolCall(
            id="c5",
            name="read_source",
            arguments=json.dumps(
                {"source_id": "documentation", "start_line": 1, "max_lines": 5, "extra": 1}
            ),
        ),
        Phase.PLAN,
    )
    assert not res_extra.ok
    assert res_extra.code == "INVALID_ARGS"
    assert budget.tool_calls == 5


def test_registry_read_arch_read_source_and_finish_phase(
    tmp_path: Path, tiny_fixture_paths: tuple[Path, Path]
) -> None:
    _ws, reg, _budget = _make_registry(tmp_path, tiny_fixture_paths)

    arch_res = reg.dispatch(
        ToolCall(
            id="c1",
            name="read_architecture",
            arguments=json.dumps({"section": "requirements", "offset": 0, "limit": 1}),
        ),
        Phase.PLAN,
    )
    assert arch_res.ok
    assert len(arch_res.data["items"]) == 1
    assert arch_res.data["next_offset"] == 1

    src_res = reg.dispatch(
        ToolCall(
            id="c2",
            name="read_source",
            arguments=json.dumps({"source_id": "documentation", "start_line": 1, "max_lines": 2}),
        ),
        Phase.PLAN,
    )
    assert src_res.ok
    assert src_res.data["start_line"] == 1
    assert src_res.data["end_line"] == 2

    # finish_phase records candidate only
    fin = reg.dispatch(
        ToolCall(
            id="c3",
            name="finish_phase",
            arguments=json.dumps({"phase": "PLAN", "summary": "Ready", "blockers": []}),
        ),
        Phase.PLAN,
    )
    assert fin.ok
    assert reg.completion_candidate() == {"phase": "PLAN", "summary": "Ready", "blockers": []}
    reg.reset_completion_candidate()
    assert reg.completion_candidate() is None


def test_file_tools_and_registry_error_branches(
    tmp_path: Path, tiny_fixture_paths: tuple[Path, Path]
) -> None:
    doc_p, view_p = tiny_fixture_paths
    doc_text = doc_p.read_text(encoding="utf-8")
    view_text = view_p.read_text(encoding="utf-8")
    arch = preprocess(doc_text, view_text)
    ws = Workspace.create(tmp_path)
    plan = PlanStore(ws, arch)
    budget = _FakeBudget()
    recorded: list[object] = []

    class _FakeRunner:
        def __init__(self) -> None:
            self.mode = "ok"

        def run(self, recipe: str, _timeout: int):
            from agent_app.runner import CommandResult

            if self.mode == "skipped":
                return CommandResult(
                    recipe, [recipe], -1, 1, "", "denied", False, False, True, "h1", "CMD-1"
                )
            if self.mode == "timeout":
                return CommandResult(
                    recipe, [recipe], -1, 1, "", "timeout", True, False, False, "h1", "CMD-2"
                )
            if self.mode == "fail":
                return CommandResult(
                    recipe, [recipe], 1, 1, "1 failed", "", False, False, False, "h1", "CMD-3"
                )
            if self.mode == "cancel":
                return CommandResult(
                    recipe, [recipe], -1, 1, "", "", False, True, False, "h1", "CMD-4"
                )
            return CommandResult(
                recipe, [recipe], 0, 1, "1 passed", "", False, False, False, "h1", "CMD-5"
            )

    runner = _FakeRunner()
    reg = ToolRegistry(
        workspace=ws,
        architecture=arch,
        sources={"documentation": doc_text, "views": view_text},
        plan=plan,
        runner=runner,
        budget=budget,
        cancel=threading.Event(),
        record_command=recorded.append,
    )

    # list_dir missing / file not dir
    assert list_dir(ws, "missing", 1, 0, 10).code == "NOT_FOUND"
    ws.atomic_write("dup.py", "aaa\naaa\n", create_only=True)
    assert list_dir(ws, "dup.py", 1, 0, 10).code == "INVALID_ARGS"

    # read_file missing / start_line > total / invalid utf8
    assert read_file(ws, "nope.py", 1, 10).code == "NOT_FOUND"
    assert read_file(ws, "dup.py", 99, 10).code == "INVALID_ARGS"
    (ws.project / "bad.txt").write_bytes(b"\xff\xfe\xfd")
    assert read_file(ws, "bad.txt", 1, 10).code == "PATH_DENIED"

    # edit_file duplicate match & stale hash
    dup_sha = read_file(ws, "dup.py", 1, 10).data["sha256"]
    assert edit_file(ws, "dup.py", "aaa", "bbb", dup_sha).code == "AMBIGUOUS_EDIT"
    assert (
        reg.dispatch(
            ToolCall(
                "e1",
                "edit_file",
                json.dumps(
                    {"path": "dup.py", "old": "aaa", "new": "aaa", "expected_sha256": dup_sha}
                ),
            ),
            Phase.GENERATE,
        ).code
        == "INVALID_ARGS"
    )
    assert (
        reg.dispatch(
            ToolCall(
                "e2",
                "edit_file",
                json.dumps(
                    {"path": "dup.py", "old": "aaa", "new": "bbb", "expected_sha256": "0" * 64}
                ),
            ),
            Phase.GENERATE,
        ).code
        == "STALE_HASH"
    )

    # Oversized arguments (>512 KiB)
    huge_args = '{"path":"a.py","content":"' + ("x" * (520 * 1024)) + '","expected_sha256":null}'
    assert (
        reg.dispatch(ToolCall("big", "write_file", huge_args), Phase.GENERATE).code
        == "INVALID_ARGS"
    )

    # finish_phase wrong phase
    assert (
        reg.dispatch(
            ToolCall(
                "fp",
                "finish_phase",
                json.dumps({"phase": "VERIFY", "summary": "x", "blockers": []}),
            ),
            Phase.PLAN,
        ).code
        == "PHASE_DENIED"
    )

    # run_command branches in VERIFY
    for mode, expected_code in [
        ("skipped", "EXEC_DENIED"),
        ("timeout", "EXEC_TIMEOUT"),
        ("fail", "TEST_FAILED"),
        ("ok", "OK"),
    ]:
        runner.mode = mode
        r = reg.dispatch(
            ToolCall(
                f"rc_{mode}",
                "run_command",
                json.dumps({"recipe": "PY_TEST", "timeout_seconds": 10}),
            ),
            Phase.VERIFY,
        )
        assert r.code == expected_code
    assert len(recorded) == 4


def test_registry_summarizes_oversized_architecture_item_and_line_too_large(
    tmp_path: Path, tiny_fixture_paths: tuple[Path, Path]
) -> None:
    doc_p, view_p = tiny_fixture_paths
    doc_text = doc_p.read_text(encoding="utf-8")
    view_text = view_p.read_text(encoding="utf-8")
    arch = preprocess(doc_text, view_text)
    # Inject a large artifact (>25 KiB raw) so read_architecture exercises _summarize_item
    arch["artifacts"].append(
        {
            "id": "A-999",
            "kind": "other",
            "language": "text",
            "raw": "x" * 26_000,
            "sha256": "a" * 64,
            "declared_paths": [],
            "source_refs": [{"source_id": "documentation", "start_line": 1, "end_line": 1}],
        }
    )
    ws = Workspace.create(tmp_path)
    plan = PlanStore(ws, arch)
    reg = ToolRegistry(
        workspace=ws,
        architecture=arch,
        sources={"documentation": "y" * 26_000, "views": view_text},
        plan=plan,
        runner=None,
        budget=_FakeBudget(),
        cancel=threading.Event(),
        record_command=lambda _r: None,
    )
    res_arch = reg.dispatch(
        ToolCall(
            "ra1",
            "read_architecture",
            json.dumps({"section": "artifacts", "offset": 0, "limit": 10}),
        ),
        Phase.PLAN,
    )
    assert res_arch.ok
    assert "raw" in res_arch.data["truncated_fields"]

    # Oversized single line in read_source -> LINE_TOO_LARGE
    res_src = reg.dispatch(
        ToolCall(
            "rs1",
            "read_source",
            json.dumps({"source_id": "documentation", "start_line": 1, "max_lines": 5}),
        ),
        Phase.PLAN,
    )
    assert not res_src.ok
    assert res_src.code == "LINE_TOO_LARGE"


def test_validation_feedback_multiple_errors_and_short_stringified_plan(
    tmp_path: Path, tiny_fixture_paths: tuple[Path, Path]
) -> None:
    doc_p, view_p = tiny_fixture_paths
    doc_text = doc_p.read_text(encoding="utf-8")
    view_text = view_p.read_text(encoding="utf-8")
    arch = preprocess(doc_text, view_text)
    ws = Workspace.create(tmp_path)
    plan_store = PlanStore(ws, arch)
    reg = ToolRegistry(
        workspace=ws,
        architecture=arch,
        sources={"documentation": doc_text, "views": view_text},
        plan=plan_store,
        runner=None,
        budget=_FakeBudget(),
        cancel=threading.Event(),
        record_command=lambda _r: None,
    )

    # 1. Plan with 4 distinct schema mistakes -> 4 entries returned, each < 300 chars
    bad_plan = copy.deepcopy(_valid_plan_for_tiny())
    bad_plan["stack"] = "RUST"
    del bad_plan["files"][0]["requirement_ids"]
    del bad_plan["todos"][0]["evidence"]
    bad_plan["extra_top_key"] = "unexpected"
    res4 = reg.dispatch(
        ToolCall("c4", "submit_plan", json.dumps({"expected_revision": 0, "plan": bad_plan})),
        Phase.PLAN,
    )
    assert not res4.ok
    assert res4.code == "INVALID_ARGS"
    errs = res4.data["errors"]
    assert len(errs) == 4
    for entry in errs:
        assert "path" in entry and "expected" in entry and "got" in entry
        assert len(json.dumps(entry)) <= 300
    assert res4.data.get("example") == "submit_plan"

    # 2. Stringified plan (>1200 chars) -> short message < 400 chars saying plan must be an object
    huge_str_plan = json.dumps(_valid_plan_for_tiny()) + (" " * 400)
    res_str = reg.dispatch(
        ToolCall(
            "c_str",
            "submit_plan",
            json.dumps({"expected_revision": 0, "plan": huge_str_plan}),
        ),
        Phase.PLAN,
    )
    assert not res_str.ok
    assert res_str.code == "INVALID_ARGS"
    msg = res_str.data["message"]
    assert len(msg) < 400
    assert "plan must be an object, got string" in msg


def test_submit_plan_refused_outside_plan_with_next_missing_file(
    tmp_path: Path, tiny_fixture_paths: tuple[Path, Path]
) -> None:
    ws, reg, _budget = _make_registry(tmp_path, tiny_fixture_paths)
    plan_payload = _valid_plan_for_tiny()
    res_plan = reg.dispatch(
        ToolCall("p1", "submit_plan", json.dumps({"expected_revision": 0, "plan": plan_payload})),
        Phase.PLAN,
    )
    assert res_plan.ok

    # First missing planned file is README.md; create it so next missing becomes Dockerfile
    ws.atomic_write("README.md", "# Tiny\n", expected_sha256=None)

    res_gen = reg.dispatch(
        ToolCall("p2", "submit_plan", json.dumps({"expected_revision": 1, "plan": plan_payload})),
        Phase.GENERATE,
    )
    assert not res_gen.ok
    assert res_gen.code == "PHASE_DENIED"
    assert (
        "The plan is already approved. You are in GENERATE. "
        "Write the next missing file: Dockerfile." in res_gen.data["message"]
    )
    assert "Dockerfile" in res_gen.data.get("next_step", "")

    res_ver = reg.dispatch(
        ToolCall("p3", "submit_plan", json.dumps({"expected_revision": 1, "plan": plan_payload})),
        Phase.VERIFY,
    )
    assert not res_ver.ok
    assert res_ver.code == "PHASE_DENIED"
    assert "The plan is already approved. You are in VERIFY." in res_ver.data["message"]


def test_write_file_optional_expected_sha256_and_conflict_current_hash(
    tmp_path: Path, tiny_fixture_paths: tuple[Path, Path]
) -> None:
    _ws, reg, _budget = _make_registry(tmp_path, tiny_fixture_paths)

    # 1. Create new file omitting expected_sha256 completely -> OK
    res_new = reg.dispatch(
        ToolCall("w1", "write_file", json.dumps({"path": "src/app.py", "content": "x = 1\n"})),
        Phase.GENERATE,
    )
    assert res_new.ok, res_new.data
    sha1 = res_new.data["sha256"]

    # 2. Overwrite existing without hash -> FILE_EXISTS with current_sha256, then retry succeeds
    res_exists = reg.dispatch(
        ToolCall("w2", "write_file", json.dumps({"path": "src/app.py", "content": "x = 2\n"})),
        Phase.GENERATE,
    )
    assert not res_exists.ok
    assert res_exists.code == "FILE_EXISTS"
    assert res_exists.data["current_sha256"] == sha1
    assert sha1 in res_exists.data["message"]

    res_retry = reg.dispatch(
        ToolCall(
            "w3",
            "write_file",
            json.dumps(
                {
                    "path": "src/app.py",
                    "content": "x = 2\n",
                    "expected_sha256": res_exists.data["current_sha256"],
                }
            ),
        ),
        Phase.GENERATE,
    )
    assert res_retry.ok, res_retry.data
    sha2 = res_retry.data["sha256"]

    # 3. Overwrite with wrong hash -> STALE_HASH with current_sha256
    res_stale = reg.dispatch(
        ToolCall(
            "w4",
            "write_file",
            json.dumps({"path": "src/app.py", "content": "x = 3\n", "expected_sha256": "0" * 64}),
        ),
        Phase.GENERATE,
    )
    assert not res_stale.ok
    assert res_stale.code == "STALE_HASH"
    assert res_stale.data["current_sha256"] == sha2
    assert sha2 in res_stale.data["message"]

    # 4. Null expected_sha256 still works for another new file
    res_null = reg.dispatch(
        ToolCall(
            "w5",
            "write_file",
            json.dumps({"path": "README.md", "content": "# Hi\n", "expected_sha256": None}),
        ),
        Phase.GENERATE,
    )
    assert res_null.ok, res_null.data


def test_feedback_enum_wording_and_deduplication(
    tmp_path: Path, tiny_fixture_paths: tuple[Path, Path]
) -> None:
    _ws, reg, _budget = _make_registry(tmp_path, tiny_fixture_paths)
    bad_plan = copy.deepcopy(_valid_plan_for_tiny())
    bad_plan["stack"] = 5
    res = reg.dispatch(
        ToolCall("c_enum", "submit_plan", json.dumps({"expected_revision": 0, "plan": bad_plan})),
        Phase.PLAN,
    )
    assert not res.ok
    assert res.code == "INVALID_ARGS"
    errs = res.data["errors"]
    stack_entries = [e for e in errs if e["path"] == "plan.stack"]
    assert len(stack_entries) == 1
    assert "an one of" not in res.data["message"]
    assert "an one of" not in stack_entries[0]["problem"]
    assert "one of [" in stack_entries[0]["expected"] or "one of [" in stack_entries[0]["problem"]
