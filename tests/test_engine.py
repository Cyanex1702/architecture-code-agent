"""End-to-end scripted AgentEngine tests covering repair, premature finish, denial, and cancel."""

from __future__ import annotations

import json
import threading
from pathlib import Path

from agent_app.engine import AgentEngine
from agent_app.models import (
    ModelTurn,
    RunEvent,
    RunRequest,
    RunStatus,
    Settings,
    ToolCall,
    Usage,
)
from agent_app.runner import CommandResult, CommandRunner, Recipe
from tests.test_plan import _valid_plan_for_tiny


class _ScriptedClient:
    def __init__(self, turns: list[ModelTurn], on_call=None) -> None:
        self._turns = list(turns)
        self._on_call = on_call
        self.recorded_messages: list[list[dict]] = []
        self.recorded_tools: list[list[str]] = []

    def complete(self, messages, tools, _max_tokens, cancel):
        self.recorded_messages.append(messages)
        self.recorded_tools.append([t["function"]["name"] for t in tools])
        if self._on_call is not None:
            self._on_call(len(self.recorded_messages), cancel)
        if not self._turns:
            raise AssertionError("ScriptedClient ran out of scripted turns!")
        return self._turns.pop(0)

    def close(self) -> None:
        pass


class _ScriptedRunner(CommandRunner):
    def __init__(self, ws, cancel, approve, emit, redactor, allow_execution, _rem) -> None:
        super().__init__(
            ws,
            cancel,
            approve,
            emit,
            redactor,
            allow_execution=allow_execution,
            python_executable=Path(r"C:\Python311\python.exe"),
        )
        self._seq = 0

    def available_recipes(self) -> list[str]:
        return [Recipe.PY_INSTALL.value, Recipe.PY_TEST.value]

    def run(self, recipe: str, timeout_seconds: int) -> CommandResult:
        self._seq += 1
        snap = self._workspace.snapshot()
        ws_hash = snap["manifest_hash"]
        req_hash = snap["files"]["requirements.txt"]["sha256"]
        ev_id = f"CMD-{self._seq:03d}"

        if not self._allow_execution:
            return CommandResult(
                recipe=recipe,
                argv_display=[recipe],
                exit_code=-1,
                duration_ms=1,
                stdout_tail="",
                stderr_tail="Execution disabled",
                timed_out=False,
                cancelled=False,
                skipped=True,
                workspace_hash=ws_hash,
                evidence_id=ev_id,
                manifest_file_hash=req_hash,
            )

        if recipe == Recipe.PY_INSTALL.value:
            return CommandResult(
                recipe=recipe,
                argv_display=["pip", "install"],
                exit_code=0,
                duration_ms=10,
                stdout_tail="Successfully installed pytest",
                stderr_tail="",
                timed_out=False,
                cancelled=False,
                skipped=False,
                workspace_hash=ws_hash,
                evidence_id=ev_id,
                manifest_file_hash=req_hash,
            )
        # First PY_TEST fails until app.py contains "return a + b"
        app_text = (self._workspace.project / "app.py").read_text(encoding="utf-8")
        if "return a + b" not in app_text:
            return CommandResult(
                recipe=recipe,
                argv_display=["pytest", "-q"],
                exit_code=1,
                duration_ms=10,
                stdout_tail="1 failed",
                stderr_tail="AssertionError: expected 3",
                timed_out=False,
                cancelled=False,
                skipped=False,
                workspace_hash=ws_hash,
                evidence_id=ev_id,
            )
        return CommandResult(
            recipe=recipe,
            argv_display=["pytest", "-q"],
            exit_code=0,
            duration_ms=10,
            stdout_tail="2 passed in 0.02s",
            stderr_tail="",
            timed_out=False,
            cancelled=False,
            skipped=False,
            workspace_hash=ws_hash,
            evidence_id=ev_id,
        )


def _tc(cid: str, name: str, args: dict) -> ToolCall:
    return ToolCall(id=cid, name=name, arguments=json.dumps(args))


def test_engine_full_scripted_plan_generate_repair_verify(
    tmp_path: Path, tiny_fixture_paths: tuple[Path, Path]
) -> None:
    doc_p, view_p = tiny_fixture_paths
    plan_payload = _valid_plan_for_tiny()

    turns = [
        # PLAN turn 1: read architecture
        ModelTurn(
            None,
            [_tc("p1", "read_architecture", {"section": "requirements", "offset": 0, "limit": 5})],
            "tool_calls",
            Usage(100, 30, 0),
        ),
        # PLAN turn 2: submit valid plan
        ModelTurn(
            None,
            [_tc("p2", "submit_plan", {"expected_revision": 0, "plan": plan_payload})],
            "tool_calls",
            Usage(200, 80, 50),
        ),
        # PLAN turn 3: finish PLAN
        ModelTurn(
            None,
            [_tc("p3", "finish_phase", {"phase": "PLAN", "summary": "Plan ready", "blockers": []})],
            "tool_calls",
            Usage(100, 20, 50),
        ),
        # GENERATE turn 1: premature finish rejected by gate, then writes files
        ModelTurn(
            None,
            [
                _tc(
                    "g0",
                    "finish_phase",
                    {"phase": "GENERATE", "summary": "Premature", "blockers": []},
                )
            ],
            "tool_calls",
            Usage(100, 20, 0),
        ),
        # GENERATE turn 2: write all planned files (app.py initially buggy!)
        ModelTurn(
            None,
            [
                _tc(
                    "g1",
                    "write_file",
                    {
                        "path": "README.md",
                        "content": "# Tiny\nRun: app.py\nTest: pytest\n",
                        "expected_sha256": None,
                    },
                ),
                _tc(
                    "g2",
                    "write_file",
                    {
                        "path": "Dockerfile",
                        "content": "FROM python:3.11-slim\n",
                        "expected_sha256": None,
                    },
                ),
                _tc(
                    "g3",
                    "write_file",
                    {
                        "path": "requirements.txt",
                        "content": "pytest==9.2.0\n",
                        "expected_sha256": None,
                    },
                ),
                _tc(
                    "g4",
                    "write_file",
                    {
                        "path": "app.py",
                        "content": "def add(a, b):\n    return a - b\n",
                        "expected_sha256": None,
                    },
                ),
                _tc(
                    "g5",
                    "write_file",
                    {
                        "path": "tests/test_app.py",
                        "content": (
                            "from app import add\ndef test_add():\n    assert add(1, 2) == 3\n"
                        ),
                        "expected_sha256": None,
                    },
                ),
                _tc(
                    "g6",
                    "write_file",
                    {
                        "path": "docs/traceability.csv",
                        "content": "ID,Files\nFR-1,app.py\nASR-1,app.py\n",
                        "expected_sha256": None,
                    },
                ),
                _tc(
                    "g7",
                    "write_file",
                    {
                        "path": "docs/architecture-decisions.md",
                        "content": "# Decisions\nSQLite.\n",
                        "expected_sha256": None,
                    },
                ),
            ],
            "tool_calls",
            Usage(300, 200, 0),
        ),
        # GENERATE turn 3: update todos
        ModelTurn(
            None,
            [
                _tc(
                    "g8",
                    "update_todo",
                    {
                        "todo_id": "TODO-1",
                        "status": "done",
                        "evidence": ["app.py"],
                        "expected_revision": 1,
                    },
                ),
                _tc(
                    "g9",
                    "update_todo",
                    {
                        "todo_id": "TODO-2",
                        "status": "done",
                        "evidence": ["tests/test_app.py"],
                        "expected_revision": 2,
                    },
                ),
            ],
            "tool_calls",
            Usage(150, 40, 0),
        ),
        # GENERATE turn 4: finish GENERATE
        ModelTurn(
            None,
            [
                _tc(
                    "g10",
                    "finish_phase",
                    {"phase": "GENERATE", "summary": "Generated", "blockers": []},
                )
            ],
            "tool_calls",
            Usage(100, 20, 0),
        ),
        # VERIFY turn 1: install + failing test
        ModelTurn(
            None,
            [
                _tc("v1", "run_command", {"recipe": "PY_INSTALL", "timeout_seconds": 60}),
                _tc("v2", "run_command", {"recipe": "PY_TEST", "timeout_seconds": 60}),
            ],
            "tool_calls",
            Usage(150, 40, 0),
        ),
        # VERIFY turn 2: read app.py to get SHA256
        ModelTurn(
            None,
            [_tc("v3", "read_file", {"path": "app.py", "start_line": 1, "max_lines": 20})],
            "tool_calls",
            Usage(100, 20, 0),
        ),
    ]

    client_holder: list[_ScriptedClient] = []

    def client_factory(_key, _settings, _budget, _emit):
        # Dynamically inject edit_file turn with exact SHA once app.py is read, or compute SHA now!
        from agent_app.workspace import sha256_bytes

        buggy_sha = sha256_bytes(b"def add(a, b):\n    return a - b\n")
        all_turns = turns + [
            ModelTurn(
                None,
                [
                    _tc(
                        "v4",
                        "edit_file",
                        {
                            "path": "app.py",
                            "old": "return a - b",
                            "new": "return a + b",
                            "expected_sha256": buggy_sha,
                        },
                    )
                ],
                "tool_calls",
                Usage(120, 30, 0),
            ),
            ModelTurn(
                None,
                [_tc("v5", "run_command", {"recipe": "PY_TEST", "timeout_seconds": 60})],
                "tool_calls",
                Usage(120, 20, 0),
            ),
            ModelTurn(
                None,
                [
                    _tc(
                        "v6",
                        "finish_phase",
                        {"phase": "VERIFY", "summary": "All tests pass.", "blockers": []},
                    )
                ],
                "tool_calls",
                Usage(100, 20, 0),
            ),
        ]
        c = _ScriptedClient(all_turns)
        client_holder.append(c)
        return c

    events = []
    engine = AgentEngine(
        client_factory,
        events.append,
        lambda _req: True,
        runner_factory=_ScriptedRunner,
    )
    req = RunRequest(
        doc=doc_p,
        views=view_p,
        output_parent=tmp_path,
        settings=Settings(),
        allow_execution=True,
    )
    res = engine.run(req, "sk-test-1234567890", threading.Event())
    assert res.status == RunStatus.SUCCESS
    assert res.root is not None
    assert (res.root / "RUN_REPORT.md").is_file()
    assert (res.root / ".agent" / "manifest.json").is_file()
    assert (res.root / ".agent" / "verification.json").is_file()
    assert "sk-test-1234567890" not in (res.root / "RUN_REPORT.md").read_text(encoding="utf-8")

    # Verify phase tool separation
    assert "write_file" not in client_holder[0].recorded_tools[0]
    assert "run_command" in client_holder[0].recorded_tools[-1]


def test_engine_denied_execution_returns_partial_and_cancellation_preserves_report(
    tmp_path: Path, tiny_fixture_paths: tuple[Path, Path]
) -> None:
    doc_p, view_p = tiny_fixture_paths
    plan_payload = _valid_plan_for_tiny()

    def make_turns():
        return [
            ModelTurn(
                None,
                [_tc("p1", "submit_plan", {"expected_revision": 0, "plan": plan_payload})],
                "tool_calls",
                Usage(50, 20, 0),
            ),
            ModelTurn(
                None,
                [_tc("p2", "finish_phase", {"phase": "PLAN", "summary": "ok", "blockers": []})],
                "tool_calls",
                Usage(50, 10, 0),
            ),
            ModelTurn(
                None,
                [
                    _tc(
                        "g1",
                        "write_file",
                        {
                            "path": "README.md",
                            "content": "# T\nRun: python app.py\nTest: pytest\n",
                            "expected_sha256": None,
                        },
                    ),
                    _tc(
                        "g2",
                        "write_file",
                        {
                            "path": "Dockerfile",
                            "content": "FROM python:3.11\n",
                            "expected_sha256": None,
                        },
                    ),
                    _tc(
                        "g3",
                        "write_file",
                        {
                            "path": "requirements.txt",
                            "content": "pytest==9.2.0\n",
                            "expected_sha256": None,
                        },
                    ),
                    _tc(
                        "g4",
                        "write_file",
                        {
                            "path": "app.py",
                            "content": "def x(): return 1\n",
                            "expected_sha256": None,
                        },
                    ),
                    _tc(
                        "g5",
                        "write_file",
                        {
                            "path": "tests/test_app.py",
                            "content": "def test_x(): assert 1 == 1\n",
                            "expected_sha256": None,
                        },
                    ),
                    _tc(
                        "g6",
                        "write_file",
                        {
                            "path": "docs/traceability.csv",
                            "content": "FR-1,ASR-1\n",
                            "expected_sha256": None,
                        },
                    ),
                    _tc(
                        "g7",
                        "write_file",
                        {
                            "path": "docs/architecture-decisions.md",
                            "content": "# D\n",
                            "expected_sha256": None,
                        },
                    ),
                ],
                "tool_calls",
                Usage(100, 100, 0),
            ),
            ModelTurn(
                None,
                [
                    _tc(
                        "g8",
                        "update_todo",
                        {
                            "todo_id": "TODO-1",
                            "status": "done",
                            "evidence": ["app.py"],
                            "expected_revision": 1,
                        },
                    ),
                    _tc(
                        "g9",
                        "update_todo",
                        {
                            "todo_id": "TODO-2",
                            "status": "done",
                            "evidence": ["tests/test_app.py"],
                            "expected_revision": 2,
                        },
                    ),
                ],
                "tool_calls",
                Usage(50, 20, 0),
            ),
            ModelTurn(
                None,
                [
                    _tc(
                        "g10",
                        "finish_phase",
                        {"phase": "GENERATE", "summary": "done", "blockers": []},
                    )
                ],
                "tool_calls",
                Usage(50, 10, 0),
            ),
            ModelTurn(
                None,
                [_tc("v1", "run_command", {"recipe": "PY_TEST", "timeout_seconds": 30})],
                "tool_calls",
                Usage(50, 10, 0),
            ),
            ModelTurn(
                None,
                [
                    _tc(
                        "v2",
                        "finish_phase",
                        {
                            "phase": "VERIFY",
                            "summary": "skipped",
                            "blockers": ["Execution disabled"],
                        },
                    )
                ],
                "tool_calls",
                Usage(50, 10, 0),
            ),
        ]

    engine1 = AgentEngine(
        lambda *_a: _ScriptedClient(make_turns()),
        lambda _e: None,
        lambda _r: False,
        runner_factory=_ScriptedRunner,
    )
    res_partial = engine1.run(
        RunRequest(doc_p, view_p, tmp_path, Settings(), allow_execution=False),
        "sk-12345678",
        threading.Event(),
    )
    assert res_partial.status == RunStatus.PARTIAL
    assert (res_partial.root / "RUN_REPORT.md").is_file()

    # Cancellation during turn 2
    def cancel_on_turn2(call_idx: int, cancel: threading.Event) -> None:
        if call_idx == 2:
            cancel.set()

    engine2 = AgentEngine(
        lambda *_a: _ScriptedClient(make_turns(), on_call=cancel_on_turn2),
        lambda _e: None,
        lambda _r: False,
        runner_factory=_ScriptedRunner,
    )
    res_cancel = engine2.run(
        RunRequest(doc_p, view_p, tmp_path, Settings(), allow_execution=False),
        "sk-12345678",
        threading.Event(),
    )
    assert res_cancel.status == RunStatus.CANCELLED
    assert (res_cancel.root / "RUN_REPORT.md").is_file()


def test_engine_protocol_stalls_repair_cap_and_error_paths(
    tmp_path: Path, tiny_fixture_paths: tuple[Path, Path]
) -> None:
    doc_p, view_p = tiny_fixture_paths
    plan_payload = _valid_plan_for_tiny()

    # 1. Identical doc and views -> FAILED with report
    e_same = AgentEngine(lambda *_a: _ScriptedClient([]), lambda _e: None, lambda _r: False)
    r_same = e_same.run(
        RunRequest(doc_p, doc_p, tmp_path, Settings(), allow_execution=False),
        "sk-12345678",
        threading.Event(),
    )
    assert r_same.status == RunStatus.FAILED
    assert (r_same.root / "RUN_REPORT.md").is_file()

    # 2. Empty turns -> NO_PROGRESS after 2 empty turns
    e_empty = AgentEngine(
        lambda *_a: _ScriptedClient(
            [
                ModelTurn("thinking aloud", [], "stop", Usage(10, 5, 0)),
                ModelTurn("still no tool", [], "stop", Usage(10, 5, 0)),
            ]
        ),
        lambda _e: None,
        lambda _r: False,
    )
    r_empty = e_empty.run(
        RunRequest(doc_p, view_p, tmp_path, Settings(), allow_execution=False),
        "sk-12345678",
        threading.Event(),
    )
    assert r_empty.status == RunStatus.FAILED
    assert "NO_PROGRESS" in r_empty.reason

    # 3. Duplicate tool_call ID -> PROVIDER_PROTOCOL failure
    e_dup = AgentEngine(
        lambda *_a: _ScriptedClient(
            [
                ModelTurn(
                    None,
                    [
                        _tc(
                            "dup1", "list_dir", {"path": ".", "depth": 1, "offset": 0, "limit": 10}
                        ),
                        _tc(
                            "dup1", "list_dir", {"path": ".", "depth": 1, "offset": 0, "limit": 10}
                        ),
                    ],
                    "tool_calls",
                    Usage(10, 5, 0),
                )
            ]
        ),
        lambda _e: None,
        lambda _r: False,
    )
    r_dup = e_dup.run(
        RunRequest(doc_p, view_p, tmp_path, Settings(), allow_execution=False),
        "sk-12345678",
        threading.Event(),
    )
    assert r_dup.status == RunStatus.FAILED
    assert "PROVIDER_PROTOCOL" in r_dup.reason

    # 4. finish_phase mixed with other calls -> INVALID_BATCH, plus 3x stall -> NO_PROGRESS
    e_stall = AgentEngine(
        lambda *_a: _ScriptedClient(
            [
                ModelTurn(
                    None,
                    [
                        _tc("m1", "list_dir", {"path": ".", "depth": 1, "offset": 0, "limit": 10}),
                        _tc(
                            "m2", "finish_phase", {"phase": "PLAN", "summary": "x", "blockers": []}
                        ),
                    ],
                    "tool_calls",
                    Usage(10, 5, 0),
                ),
                ModelTurn(
                    None,
                    [_tc("s1", "list_dir", {"path": ".", "depth": 1, "offset": 0, "limit": 10})],
                    "tool_calls",
                    Usage(10, 5, 0),
                ),
                ModelTurn(
                    None,
                    [_tc("s2", "list_dir", {"path": ".", "depth": 1, "offset": 0, "limit": 10})],
                    "tool_calls",
                    Usage(10, 5, 0),
                ),
                ModelTurn(
                    None,
                    [_tc("s3", "list_dir", {"path": ".", "depth": 1, "offset": 0, "limit": 10})],
                    "tool_calls",
                    Usage(10, 5, 0),
                ),
            ]
        ),
        lambda _e: None,
        lambda _r: False,
    )
    r_stall = e_stall.run(
        RunRequest(doc_p, view_p, tmp_path, Settings(), allow_execution=False),
        "sk-12345678",
        threading.Event(),
    )
    assert r_stall.status == RunStatus.FAILED
    assert "NO_PROGRESS" in r_stall.reason

    # 5. Exceeding max 3 repair cycles in VERIFY lands PARTIAL
    from agent_app.workspace import sha256_bytes

    sha_bad0 = sha256_bytes(b"def add(a, b): return 0\n")
    sha_bad1 = sha256_bytes(b"def add(a, b): return 1\n")
    sha_bad2 = sha256_bytes(b"def add(a, b): return 2\n")
    sha_bad3 = sha256_bytes(b"def add(a, b): return 4\n")
    repair_turns = [
        ModelTurn(
            None,
            [_tc("rp1", "submit_plan", {"expected_revision": 0, "plan": plan_payload})],
            "tool_calls",
            Usage(10, 5, 0),
        ),
        ModelTurn(
            None,
            [_tc("rp2", "finish_phase", {"phase": "PLAN", "summary": "ok", "blockers": []})],
            "tool_calls",
            Usage(10, 5, 0),
        ),
        ModelTurn(
            None,
            [
                _tc(
                    "rg1",
                    "write_file",
                    {
                        "path": "README.md",
                        "content": "# T\nRun: python app.py\nTest: pytest\n",
                        "expected_sha256": None,
                    },
                ),
                _tc(
                    "rg2",
                    "write_file",
                    {
                        "path": "Dockerfile",
                        "content": "FROM python:3.11\n",
                        "expected_sha256": None,
                    },
                ),
                _tc(
                    "rg3",
                    "write_file",
                    {
                        "path": "requirements.txt",
                        "content": "pytest==9.2.0\n",
                        "expected_sha256": None,
                    },
                ),
                _tc(
                    "rg4",
                    "write_file",
                    {
                        "path": "app.py",
                        "content": "def add(a, b): return 0\n",
                        "expected_sha256": None,
                    },
                ),
                _tc(
                    "rg5",
                    "write_file",
                    {
                        "path": "tests/test_app.py",
                        "content": "def test_a(): assert True\n",
                        "expected_sha256": None,
                    },
                ),
                _tc(
                    "rg6",
                    "write_file",
                    {
                        "path": "docs/traceability.csv",
                        "content": "FR-1,ASR-1\n",
                        "expected_sha256": None,
                    },
                ),
                _tc(
                    "rg7",
                    "write_file",
                    {
                        "path": "docs/architecture-decisions.md",
                        "content": "# D\n",
                        "expected_sha256": None,
                    },
                ),
            ],
            "tool_calls",
            Usage(10, 5, 0),
        ),
        ModelTurn(
            None,
            [
                _tc(
                    "rg8",
                    "update_todo",
                    {
                        "todo_id": "TODO-1",
                        "status": "done",
                        "evidence": ["app.py"],
                        "expected_revision": 1,
                    },
                ),
                _tc(
                    "rg9",
                    "update_todo",
                    {
                        "todo_id": "TODO-2",
                        "status": "done",
                        "evidence": ["tests/test_app.py"],
                        "expected_revision": 2,
                    },
                ),
            ],
            "tool_calls",
            Usage(10, 5, 0),
        ),
        ModelTurn(
            None,
            [_tc("rg10", "finish_phase", {"phase": "GENERATE", "summary": "ok", "blockers": []})],
            "tool_calls",
            Usage(10, 5, 0),
        ),
        ModelTurn(
            None,
            [_tc("rv0", "run_command", {"recipe": "PY_INSTALL", "timeout_seconds": 30})],
            "tool_calls",
            Usage(10, 5, 0),
        ),
        ModelTurn(
            None,
            [_tc("rv1", "run_command", {"recipe": "PY_TEST", "timeout_seconds": 30})],
            "tool_calls",
            Usage(10, 5, 0),
        ),
        ModelTurn(
            None,
            [
                _tc(
                    "re1",
                    "write_file",
                    {
                        "path": "app.py",
                        "content": "def add(a, b): return 1\n",
                        "expected_sha256": sha_bad0,
                    },
                )
            ],
            "tool_calls",
            Usage(10, 5, 0),
        ),
        ModelTurn(
            None,
            [_tc("rv2", "run_command", {"recipe": "PY_TEST", "timeout_seconds": 30})],
            "tool_calls",
            Usage(10, 5, 0),
        ),
        ModelTurn(
            None,
            [
                _tc(
                    "re2",
                    "write_file",
                    {
                        "path": "app.py",
                        "content": "def add(a, b): return 2\n",
                        "expected_sha256": sha_bad1,
                    },
                )
            ],
            "tool_calls",
            Usage(10, 5, 0),
        ),
        ModelTurn(
            None,
            [_tc("rv3", "run_command", {"recipe": "PY_TEST", "timeout_seconds": 30})],
            "tool_calls",
            Usage(10, 5, 0),
        ),
        ModelTurn(
            None,
            [
                _tc(
                    "re3",
                    "write_file",
                    {
                        "path": "app.py",
                        "content": "def add(a, b): return 4\n",
                        "expected_sha256": sha_bad2,
                    },
                )
            ],
            "tool_calls",
            Usage(10, 5, 0),
        ),
        ModelTurn(
            None,
            [_tc("rv4", "run_command", {"recipe": "PY_TEST", "timeout_seconds": 30})],
            "tool_calls",
            Usage(10, 5, 0),
        ),
    ]
    _ = sha_bad3
    e_rep = AgentEngine(
        lambda *_a: _ScriptedClient(repair_turns),
        lambda _e: None,
        lambda _r: True,
        runner_factory=_ScriptedRunner,
    )
    r_rep = e_rep.run(
        RunRequest(doc_p, view_p, tmp_path, Settings(), allow_execution=True),
        "sk-12345678",
        threading.Event(),
    )
    assert r_rep.status == RunStatus.PARTIAL
    assert "repair cycles" in r_rep.reason


def test_engine_real_http_and_real_runner_multi_turn_plan_and_verify_gate(
    tmp_path: Path, tiny_fixture_paths: tuple[Path, Path]
) -> None:
    """Integration test for Bug 1 (.pytest_cache), Bug 2 (PLAN turns), Bug 9 (VERIFY gate)."""
    import copy
    import sys
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    from agent_app.llm import DeepSeekClient
    from agent_app.workspace import sha256_bytes

    doc_p, view_p = tiny_fixture_paths
    plan_payload = copy.deepcopy(_valid_plan_for_tiny())
    plan_payload["verification_recipes"] = ["PY_TEST"]

    buggy_app = "def add(a: int, b: int) -> int:\n    return a - b\n"
    buggy_sha = sha256_bytes(buggy_app.encode("utf-8"))

    responses_queue: list[dict] = [
        # PLAN turns 1..4: four distinct read-only turns (regression for Bug 2 NO_PROGRESS)
        {
            "tool_calls": [
                {
                    "id": "hp1",
                    "type": "function",
                    "function": {
                        "name": "read_architecture",
                        "arguments": json.dumps(
                            {"section": "requirements", "offset": 0, "limit": 5}
                        ),
                    },
                }
            ]
        },
        {
            "tool_calls": [
                {
                    "id": "hp2",
                    "type": "function",
                    "function": {
                        "name": "read_architecture",
                        "arguments": json.dumps({"section": "components", "offset": 0, "limit": 5}),
                    },
                }
            ]
        },
        {
            "tool_calls": [
                {
                    "id": "hp3",
                    "type": "function",
                    "function": {
                        "name": "read_architecture",
                        "arguments": json.dumps({"section": "diagrams", "offset": 0, "limit": 5}),
                    },
                }
            ]
        },
        {
            "tool_calls": [
                {
                    "id": "hp4",
                    "type": "function",
                    "function": {
                        "name": "read_source",
                        "arguments": json.dumps(
                            {"source": "views", "start_line": 1, "max_lines": 20}
                        ),
                    },
                }
            ]
        },
        {
            "tool_calls": [
                {
                    "id": "hp5",
                    "type": "function",
                    "function": {
                        "name": "submit_plan",
                        "arguments": json.dumps({"expected_revision": 0, "plan": plan_payload}),
                    },
                }
            ]
        },
        {
            "tool_calls": [
                {
                    "id": "hp6",
                    "type": "function",
                    "function": {
                        "name": "finish_phase",
                        "arguments": json.dumps(
                            {"phase": "PLAN", "summary": "Plan submitted.", "blockers": []}
                        ),
                    },
                }
            ]
        },
        # GENERATE: write files (app.py has intentional bug)
        {
            "tool_calls": [
                {
                    "id": "hg1",
                    "type": "function",
                    "function": {
                        "name": "write_file",
                        "arguments": json.dumps(
                            {
                                "path": "README.md",
                                "content": "# Tiny\nRun: python app.py\nTest: pytest\n",
                                "expected_sha256": None,
                            }
                        ),
                    },
                },
                {
                    "id": "hg2",
                    "type": "function",
                    "function": {
                        "name": "write_file",
                        "arguments": json.dumps(
                            {
                                "path": "Dockerfile",
                                "content": "FROM python:3.11-slim\n",
                                "expected_sha256": None,
                            }
                        ),
                    },
                },
                {
                    "id": "hg3",
                    "type": "function",
                    "function": {
                        "name": "write_file",
                        "arguments": json.dumps(
                            {
                                "path": "requirements.txt",
                                "content": "pytest==9.2.0\n",
                                "expected_sha256": None,
                            }
                        ),
                    },
                },
                {
                    "id": "hg4",
                    "type": "function",
                    "function": {
                        "name": "write_file",
                        "arguments": json.dumps(
                            {"path": "app.py", "content": buggy_app, "expected_sha256": None}
                        ),
                    },
                },
                {
                    "id": "hg5",
                    "type": "function",
                    "function": {
                        "name": "write_file",
                        "arguments": json.dumps(
                            {
                                "path": "tests/test_app.py",
                                "content": (
                                    "from app import add\n\n"
                                    "def test_add_one():\n    assert add(1, 2) == 3\n\n"
                                    "def test_add_two():\n    assert add(4, 5) == 9\n"
                                ),
                                "expected_sha256": None,
                            }
                        ),
                    },
                },
                {
                    "id": "hg6",
                    "type": "function",
                    "function": {
                        "name": "write_file",
                        "arguments": json.dumps(
                            {
                                "path": "docs/traceability.csv",
                                "content": "ID,Files\nFR-1,app.py\nASR-1,app.py\n",
                                "expected_sha256": None,
                            }
                        ),
                    },
                },
                {
                    "id": "hg7",
                    "type": "function",
                    "function": {
                        "name": "write_file",
                        "arguments": json.dumps(
                            {
                                "path": "docs/architecture-decisions.md",
                                "content": "# Decisions\nUse SQLite.\n",
                                "expected_sha256": None,
                            }
                        ),
                    },
                },
            ]
        },
        {
            "tool_calls": [
                {
                    "id": "hg8",
                    "type": "function",
                    "function": {
                        "name": "update_todo",
                        "arguments": json.dumps(
                            {
                                "todo_id": "TODO-1",
                                "status": "done",
                                "evidence": ["app.py"],
                                "expected_revision": 1,
                            }
                        ),
                    },
                },
                {
                    "id": "hg9",
                    "type": "function",
                    "function": {
                        "name": "update_todo",
                        "arguments": json.dumps(
                            {
                                "todo_id": "TODO-2",
                                "status": "done",
                                "evidence": ["tests/test_app.py"],
                                "expected_revision": 2,
                            }
                        ),
                    },
                },
            ]
        },
        {
            "tool_calls": [
                {
                    "id": "hg10",
                    "type": "function",
                    "function": {
                        "name": "finish_phase",
                        "arguments": json.dumps(
                            {"phase": "GENERATE", "summary": "Generated files.", "blockers": []}
                        ),
                    },
                }
            ]
        },
        # VERIFY turn 1: real pytest fails!
        {
            "tool_calls": [
                {
                    "id": "hv1",
                    "type": "function",
                    "function": {
                        "name": "run_command",
                        "arguments": json.dumps({"recipe": "PY_TEST", "timeout_seconds": 60}),
                    },
                }
            ]
        },
        # VERIFY turn 2: fix app.py
        {
            "tool_calls": [
                {
                    "id": "hv2",
                    "type": "function",
                    "function": {
                        "name": "edit_file",
                        "arguments": json.dumps(
                            {
                                "path": "app.py",
                                "old": "return a - b",
                                "new": "return a + b",
                                "expected_sha256": buggy_sha,
                            }
                        ),
                    },
                }
            ]
        },
        # VERIFY turn 3: premature finish_phase(VERIFY) BEFORE rerunning PY_TEST (Bug 9 regression!)
        {
            "tool_calls": [
                {
                    "id": "hv3",
                    "type": "function",
                    "function": {
                        "name": "finish_phase",
                        "arguments": json.dumps(
                            {"phase": "VERIFY", "summary": "Fixed without retest!", "blockers": []}
                        ),
                    },
                }
            ]
        },
        # VERIFY turn 4: gate rejected hv3 -> model runs PY_TEST (real pytest passes 2 passed!)
        {
            "tool_calls": [
                {
                    "id": "hv4",
                    "type": "function",
                    "function": {
                        "name": "run_command",
                        "arguments": json.dumps({"recipe": "PY_TEST", "timeout_seconds": 60}),
                    },
                }
            ]
        },
        # VERIFY turn 5: finish_phase(VERIFY) succeeds!
        {
            "tool_calls": [
                {
                    "id": "hv5",
                    "type": "function",
                    "function": {
                        "name": "finish_phase",
                        "arguments": json.dumps(
                            {"phase": "VERIFY", "summary": "Verified 2 passed.", "blockers": []}
                        ),
                    },
                }
            ]
        },
    ]

    class _MockOpenAIHandler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:  # noqa: N802
            length = int(self.headers.get("Content-Length", "0"))
            _ = self.rfile.read(length)
            turn_spec = responses_queue.pop(0)
            body = json.dumps(
                {
                    "id": "chatcmpl-test",
                    "object": "chat.completion",
                    "created": 1700000000,
                    "model": "deepseek-v4-pro",
                    "choices": [
                        {
                            "index": 0,
                            "message": {
                                "role": "assistant",
                                "content": None,
                                "tool_calls": turn_spec["tool_calls"],
                            },
                            "finish_reason": "tool_calls",
                        }
                    ],
                    "usage": {
                        "prompt_tokens": 120,
                        "completion_tokens": 40,
                        "total_tokens": 160,
                    },
                }
            ).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_args) -> None:
            pass

    class _LocalPytestRunner(CommandRunner):
        """Real subprocess CommandRunner using current test interpreter as project venv python."""

        def __init__(self, ws, cancel, approve, emit, redactor, allow_execution, rem) -> None:
            super().__init__(
                ws,
                cancel,
                approve,
                emit,
                redactor,
                allow_execution=allow_execution,
                remaining_seconds_fn=rem,
                python_executable=Path(sys.executable),
            )

        def _venv_python(self) -> Path:
            # Also seed .pytest_cache inside project/ to verify Bug 1 exclusion under real runs
            cache_file = self._workspace.project / ".pytest_cache" / "v" / "cache" / "lastfailed"
            cache_file.parent.mkdir(parents=True, exist_ok=True)
            cache_file.write_text("{}", encoding="utf-8")
            return Path(sys.executable)

    server = ThreadingHTTPServer(("127.0.0.1", 0), _MockOpenAIHandler)
    port = server.server_address[1]
    srv_thread = threading.Thread(target=server.serve_forever, daemon=True)
    srv_thread.start()
    try:
        engine = AgentEngine(
            DeepSeekClient,
            lambda _ev: None,
            lambda _req: True,
            runner_factory=_LocalPytestRunner,
        )
        res = engine.run(
            RunRequest(
                doc_p,
                view_p,
                tmp_path,
                Settings(
                    provider="custom",
                    base_url=f"http://127.0.0.1:{port}/v1",
                    model="deepseek-v4-pro",
                ),
                allow_execution=True,
            ),
            "sk-local-http-test-123456",
            threading.Event(),
        )
        assert res.status == RunStatus.SUCCESS, res.reason
        assert responses_queue == []
        assert res.root is not None
        ver_json = json.loads(
            (res.root / ".agent" / "verification.json").read_text(encoding="utf-8")
        )
        assert ver_json["test_valid"] is True
        assert ver_json["test_count"] == 2
        assert ver_json["blocking_reasons"] == []
    finally:
        server.shutdown()
        server.server_close()


def test_finish_phase_refused_without_plan_and_in_generate_verify(
    tmp_path: Path, tiny_fixture_paths: tuple[Path, Path]
) -> None:
    doc_p, view_p = tiny_fixture_paths
    seen_requests: list[list[dict]] = []
    plan = _valid_plan_for_tiny()

    # 1. Refused finish_phase in PLAN -> recorded as FINISH_REJECTED before next turn
    # 2. Succeeds in PLAN, refuses in GENERATE (missing files), writes files, succeeds GENERATE
    # 3. Refuses in VERIFY (no test run), runs PY_TEST, finishes VERIFY
    turns = [
        ModelTurn(
            None,
            [_tc("fp1", "finish_phase", {"phase": "PLAN", "summary": "premature", "blockers": []})],
            "tool_calls",
            Usage(20, 10, 0),
        ),
        ModelTurn(
            None,
            [_tc("sp1", "submit_plan", {"expected_revision": 0, "plan": plan})],
            "tool_calls",
            Usage(30, 20, 0),
        ),
        ModelTurn(
            None,
            [_tc("fp2", "finish_phase", {"phase": "PLAN", "summary": "plan ok", "blockers": []})],
            "tool_calls",
            Usage(20, 10, 0),
        ),
        # GENERATE: premature finish before creating any planned files
        ModelTurn(
            None,
            [
                _tc(
                    "fg1",
                    "finish_phase",
                    {"phase": "GENERATE", "summary": "empty", "blockers": []},
                )
            ],
            "tool_calls",
            Usage(20, 10, 0),
        ),
        # Write all planned files and mark todos done
        ModelTurn(
            None,
            [
                _tc(
                    "wf1",
                    "write_file",
                    {
                        "path": "README.md",
                        "content": "# Tiny\nRun: python app.py\nTest: pytest\n",
                        "expected_sha256": None,
                    },
                ),
                _tc(
                    "wf2",
                    "write_file",
                    {
                        "path": "Dockerfile",
                        "content": "FROM python:3.11\n",
                        "expected_sha256": None,
                    },
                ),
                _tc(
                    "wf3",
                    "write_file",
                    {"path": "requirements.txt", "content": "pytest\n", "expected_sha256": None},
                ),
                _tc(
                    "wf4",
                    "write_file",
                    {
                        "path": "docs/traceability.csv",
                        "content": "id\nFR-1\nASR-1\n",
                        "expected_sha256": None,
                    },
                ),
                _tc(
                    "wf5",
                    "write_file",
                    {
                        "path": "docs/architecture-decisions.md",
                        "content": "# Decisions\n",
                        "expected_sha256": None,
                    },
                ),
                _tc(
                    "wf6",
                    "write_file",
                    {
                        "path": "app.py",
                        "content": "def add(a, b):\n    return a + b\n",
                        "expected_sha256": None,
                    },
                ),
                _tc(
                    "wf7",
                    "write_file",
                    {
                        "path": "tests/test_app.py",
                        "content": "def test_x():\n    val = 1 + 1\n    assert val == 2\n",
                        "expected_sha256": None,
                    },
                ),
                _tc(
                    "ut1",
                    "update_todo",
                    {
                        "todo_id": "TODO-1",
                        "status": "done",
                        "evidence": ["app.py"],
                        "expected_revision": 1,
                    },
                ),
                _tc(
                    "ut2",
                    "update_todo",
                    {
                        "todo_id": "TODO-2",
                        "status": "done",
                        "evidence": ["tests/test_app.py"],
                        "expected_revision": 2,
                    },
                ),
            ],
            "tool_calls",
            Usage(50, 30, 0),
        ),
        ModelTurn(
            None,
            [
                _tc(
                    "fg2",
                    "finish_phase",
                    {"phase": "GENERATE", "summary": "generated", "blockers": []},
                )
            ],
            "tool_calls",
            Usage(20, 10, 0),
        ),
        # VERIFY: premature finish without test run
        ModelTurn(
            None,
            [
                _tc(
                    "fv1",
                    "finish_phase",
                    {"phase": "VERIFY", "summary": "no tests", "blockers": []},
                )
            ],
            "tool_calls",
            Usage(20, 10, 0),
        ),
        ModelTurn(
            None,
            [_tc("rc0", "run_command", {"recipe": "PY_INSTALL", "timeout_seconds": 30})],
            "tool_calls",
            Usage(20, 10, 0),
        ),
        ModelTurn(
            None,
            [_tc("rc1", "run_command", {"recipe": "PY_TEST", "timeout_seconds": 30})],
            "tool_calls",
            Usage(20, 10, 0),
        ),
        ModelTurn(
            None,
            [
                _tc(
                    "fv2",
                    "finish_phase",
                    {"phase": "VERIFY", "summary": "verified", "blockers": []},
                )
            ],
            "tool_calls",
            Usage(20, 10, 0),
        ),
    ]

    class _CapturingClient:
        def __init__(self) -> None:
            self._idx = 0

        def complete(self, messages, tools, max_tokens, cancel):
            seen_requests.append(messages)
            t = turns[self._idx]
            self._idx += 1
            return t

    events: list[RunEvent] = []
    engine = AgentEngine(
        lambda *_a: _CapturingClient(),
        events.append,
        lambda _r: True,
        runner_factory=_ScriptedRunner,
    )
    res = engine.run(
        RunRequest(doc_p, view_p, tmp_path, Settings(), allow_execution=True),
        "sk-12345678",
        threading.Event(),
    )
    assert res.status == RunStatus.SUCCESS, res.reason

    # Verify the tool messages seen on turns immediately after each refused finish_phase
    plan_tool_msg = json.loads(seen_requests[1][-1]["content"])
    assert plan_tool_msg["ok"] is False
    assert plan_tool_msg["code"] == "FINISH_REJECTED"
    assert "submit_plan" in plan_tool_msg["data"]["next_step"]

    gen_tool_msg = json.loads(seen_requests[4][-1]["content"])
    assert gen_tool_msg["ok"] is False
    assert gen_tool_msg["code"] == "FINISH_REJECTED"

    verify_tool_msg = json.loads(seen_requests[7][-1]["content"])
    assert verify_tool_msg["ok"] is False
    assert verify_tool_msg["code"] == "FINISH_REJECTED"

    # Also verify no finish_phase -> OK for refused calls in events
    finish_ev_codes = [
        ev.data.get("code")
        for ev in events
        if ev.kind == "tool_result" and ev.data.get("tool") == "finish_phase"
    ]
    assert finish_ev_codes == [
        "FINISH_REJECTED",
        "OK",
        "FINISH_REJECTED",
        "OK",
        "FINISH_REJECTED",
        "OK",
    ]


def test_loop_cap_scale_refused_finish_streak_and_alternating_empty_turns(
    tmp_path: Path, tiny_fixture_paths: tuple[Path, Path]
) -> None:
    doc_p, view_p = tiny_fixture_paths
    plan = _valid_plan_for_tiny()

    def _turns_7_reads_then_plan() -> list[ModelTurn]:
        seq = [
            ModelTurn(
                None,
                [
                    _tc(
                        f"r{i}",
                        "read_architecture",
                        {"section": "requirements", "offset": i, "limit": 1},
                    )
                ],
                "tool_calls",
                Usage(10, 10, 0),
            )
            for i in range(7)
        ]
        seq.extend(
            [
                ModelTurn(
                    None,
                    [_tc("sp", "submit_plan", {"expected_revision": 0, "plan": plan})],
                    "tool_calls",
                    Usage(20, 20, 0),
                ),
                ModelTurn(
                    None,
                    [_tc("fp", "finish_phase", {"phase": "PLAN", "summary": "ok", "blockers": []})],
                    "tool_calls",
                    Usage(10, 10, 0),
                ),
                ModelTurn(
                    None,
                    [
                        _tc(
                            "g1",
                            "write_file",
                            {
                                "path": "README.md",
                                "content": "# Tiny\nRun: python app.py\nTest: pytest\n",
                                "expected_sha256": None,
                            },
                        ),
                        _tc(
                            "g2",
                            "write_file",
                            {
                                "path": "Dockerfile",
                                "content": "FROM python:3.11\n",
                                "expected_sha256": None,
                            },
                        ),
                        _tc(
                            "g3",
                            "write_file",
                            {
                                "path": "requirements.txt",
                                "content": "pytest\n",
                                "expected_sha256": None,
                            },
                        ),
                        _tc(
                            "g4",
                            "write_file",
                            {
                                "path": "docs/traceability.csv",
                                "content": "FR-1,ASR-1\n",
                                "expected_sha256": None,
                            },
                        ),
                        _tc(
                            "g5",
                            "write_file",
                            {
                                "path": "docs/architecture-decisions.md",
                                "content": "# DEC-1\n",
                                "expected_sha256": None,
                            },
                        ),
                        _tc(
                            "g6",
                            "write_file",
                            {
                                "path": "app.py",
                                "content": "def add(a, b):\n    return a + b\n",
                                "expected_sha256": None,
                            },
                        ),
                        _tc(
                            "g7",
                            "write_file",
                            {
                                "path": "tests/test_app.py",
                                "content": "def test_x():\n    assert 1 + 1 == 2\n",
                                "expected_sha256": None,
                            },
                        ),
                        _tc(
                            "ut1",
                            "update_todo",
                            {
                                "todo_id": "TODO-1",
                                "status": "done",
                                "evidence": ["app.py"],
                                "expected_revision": 1,
                            },
                        ),
                        _tc(
                            "ut2",
                            "update_todo",
                            {
                                "todo_id": "TODO-2",
                                "status": "done",
                                "evidence": ["tests/test_app.py"],
                                "expected_revision": 2,
                            },
                        ),
                    ],
                    "tool_calls",
                    Usage(30, 30, 0),
                ),
                ModelTurn(
                    None,
                    [
                        _tc(
                            "fg",
                            "finish_phase",
                            {"phase": "GENERATE", "summary": "done", "blockers": []},
                        )
                    ],
                    "tool_calls",
                    Usage(10, 10, 0),
                ),
                ModelTurn(
                    None,
                    [_tc("vi", "run_command", {"recipe": "PY_INSTALL", "timeout_seconds": 30})],
                    "tool_calls",
                    Usage(10, 10, 0),
                ),
                ModelTurn(
                    None,
                    [_tc("vt", "run_command", {"recipe": "PY_TEST", "timeout_seconds": 30})],
                    "tool_calls",
                    Usage(10, 10, 0),
                ),
                ModelTurn(
                    None,
                    [
                        _tc(
                            "fv",
                            "finish_phase",
                            {"phase": "VERIFY", "summary": "done", "blockers": []},
                        )
                    ],
                    "tool_calls",
                    Usage(10, 10, 0),
                ),
            ]
        )
        return seq

    # 1. Scale 1.0 -> 7 reads + submit leaves finish on turn 9 > 8 cap -> FAILED
    e1 = AgentEngine(
        lambda *_a: _ScriptedClient(_turns_7_reads_then_plan()),
        lambda _e: None,
        lambda _r: False,
        runner_factory=_ScriptedRunner,
    )
    r1 = e1.run(
        RunRequest(doc_p, view_p, tmp_path / "s1", Settings(loop_cap_scale=1.0)),
        "sk-12345678",
        threading.Event(),
    )
    assert r1.status == RunStatus.FAILED
    assert "PLAN reached its limit of 8 turns" in r1.reason
    assert "reads=7, submits=1" in r1.reason

    # 2. Scale 3.0 -> 24 PLAN cap succeeds cleanly
    e2 = AgentEngine(
        lambda *_a: _ScriptedClient(_turns_7_reads_then_plan()),
        lambda _e: None,
        lambda _r: False,
        runner_factory=_ScriptedRunner,
    )
    r2 = e2.run(
        RunRequest(
            doc_p,
            view_p,
            tmp_path / "s3",
            Settings(provider="ollama", model="qwen2.5-coder:14b"),
            allow_execution=True,
        ),
        "ollama",
        threading.Event(),
    )
    assert r2.status == RunStatus.SUCCESS, r2.reason

    # 3. 3 refused finishes with distinct summaries -> finish_phase refused 3 times
    refuse3_turns = [
        ModelTurn(
            None,
            [
                _tc(
                    f"rf{i}",
                    "finish_phase",
                    {"phase": "PLAN", "summary": f"try {i}", "blockers": []},
                )
            ],
            "tool_calls",
            Usage(10, 5, 0),
        )
        for i in range(3)
    ]
    e3 = AgentEngine(
        lambda *_a: _ScriptedClient(refuse3_turns),
        lambda _e: None,
        lambda _r: False,
        runner_factory=_ScriptedRunner,
    )
    r3 = e3.run(
        RunRequest(doc_p, view_p, tmp_path / "refuse3", Settings()),
        "sk-12345678",
        threading.Event(),
    )
    assert r3.status == RunStatus.FAILED
    assert "finish_phase was refused 3 times" in r3.reason

    # 4. Alternating text-only and refused finish must still terminate via empty_streak
    # DeepSeek stops at 2; Ollama stops at 4.
    alt_turns_ds = [
        ModelTurn("I will plan now.", [], "stop", Usage(10, 5, 0)),
        ModelTurn(
            None,
            [_tc("rf_a", "finish_phase", {"phase": "PLAN", "summary": "alt", "blockers": []})],
            "tool_calls",
            Usage(10, 5, 0),
        ),
        ModelTurn("Still thinking...", [], "stop", Usage(10, 5, 0)),
    ]
    e4_ds = AgentEngine(
        lambda *_a: _ScriptedClient(alt_turns_ds),
        lambda _e: None,
        lambda _r: False,
        runner_factory=_ScriptedRunner,
    )
    r4_ds = e4_ds.run(
        RunRequest(doc_p, view_p, tmp_path / "alt_ds", Settings()),
        "sk-12345678",
        threading.Event(),
    )
    assert r4_ds.status == RunStatus.FAILED
    assert "2 consecutive turns with no tool calls" in r4_ds.reason

    alt_turns_ol = [
        ModelTurn("I will plan now.", [], "stop", Usage(10, 5, 0)),
        ModelTurn(
            None,
            [_tc("rf_a", "finish_phase", {"phase": "PLAN", "summary": "alt a", "blockers": []})],
            "tool_calls",
            Usage(10, 5, 0),
        ),
        ModelTurn("Thinking 2...", [], "stop", Usage(10, 5, 0)),
        ModelTurn(
            None,
            [_tc("rf_b", "finish_phase", {"phase": "PLAN", "summary": "alt b", "blockers": []})],
            "tool_calls",
            Usage(10, 5, 0),
        ),
        ModelTurn("Thinking 3...", [], "stop", Usage(10, 5, 0)),
        ModelTurn("Thinking 4...", [], "stop", Usage(10, 5, 0)),
    ]
    e4 = AgentEngine(
        lambda *_a: _ScriptedClient(alt_turns_ol),
        lambda _e: None,
        lambda _r: False,
        runner_factory=_ScriptedRunner,
    )
    r4 = e4.run(
        RunRequest(
            doc_p,
            view_p,
            tmp_path / "alt",
            Settings(provider="ollama", model="qwen2.5-coder:14b"),
        ),
        "ollama",
        threading.Event(),
    )
    assert r4.status == RunStatus.FAILED
    assert "4 consecutive turns with no tool calls" in r4.reason


def test_plan_accepted_text_turn_hints_finish_phase(
    tmp_path: Path, tiny_fixture_paths: tuple[Path, Path]
) -> None:
    doc_p, view_p = tiny_fixture_paths
    plan_payload = _valid_plan_for_tiny()
    events: list = []
    client = _ScriptedClient(
        [
            ModelTurn(
                None,
                [_tc("sp1", "submit_plan", {"expected_revision": 0, "plan": plan_payload})],
                "tool_calls",
                Usage(10, 10, 0),
            ),
            ModelTurn(
                '<tool_response>{"ok":true,"code":"OK","data":{"revision":1}}</tool_response>',
                [],
                "stop",
                Usage(10, 10, 0),
            ),
            ModelTurn(
                None,
                [
                    _tc(
                        "fp1",
                        "finish_phase",
                        {"phase": "PLAN", "summary": "plan ready", "blockers": []},
                    )
                ],
                "tool_calls",
                Usage(10, 10, 0),
            ),
            # Complete remaining phases so run exits cleanly
            *[
                ModelTurn(
                    None,
                    [
                        _tc(
                            f"wf_{i}",
                            "write_file",
                            {"path": p, "content": c, "expected_sha256": None},
                        )
                    ],
                    "tool_calls",
                    Usage(20, 20, 0),
                )
                for i, (p, c) in enumerate(
                    [
                        ("README.md", "# T\nRun: app.py\nTest: pytest\n"),
                        ("Dockerfile", "FROM python:3.11-slim\n"),
                        ("requirements.txt", "pytest\n"),
                        ("app.py", "def add(a, b):\n    return a + b\n"),
                        ("tests/test_app.py", "from app import add\nassert add(1, 2) == 3\n"),
                        ("docs/traceability.csv", "ID,Files\nFR-1,app.py\nASR-1,app.py\n"),
                        ("docs/architecture-decisions.md", "# Decisions\nClean.\n"),
                    ]
                )
            ],
            ModelTurn(
                None,
                [
                    _tc(
                        "ut1",
                        "update_todo",
                        {
                            "todo_id": "TODO-1",
                            "status": "done",
                            "evidence": ["app.py"],
                            "expected_revision": 1,
                        },
                    ),
                    _tc(
                        "ut2",
                        "update_todo",
                        {
                            "todo_id": "TODO-2",
                            "status": "done",
                            "evidence": ["tests/test_app.py"],
                            "expected_revision": 2,
                        },
                    ),
                ],
                "tool_calls",
                Usage(20, 20, 0),
            ),
            ModelTurn(
                None,
                [
                    _tc(
                        "fg1",
                        "finish_phase",
                        {"phase": "GENERATE", "summary": "ok", "blockers": []},
                    )
                ],
                "tool_calls",
                Usage(10, 10, 0),
            ),
            ModelTurn(
                None,
                [_tc("vi", "run_command", {"recipe": "PY_INSTALL", "timeout_seconds": 30})],
                "tool_calls",
                Usage(10, 10, 0),
            ),
            ModelTurn(
                None,
                [_tc("vt", "run_command", {"recipe": "PY_TEST", "timeout_seconds": 30})],
                "tool_calls",
                Usage(10, 10, 0),
            ),
            ModelTurn(
                None,
                [_tc("fv1", "finish_phase", {"phase": "VERIFY", "summary": "ok", "blockers": []})],
                "tool_calls",
                Usage(10, 10, 0),
            ),
        ]
    )
    engine = AgentEngine(
        lambda *_a: client,
        events.append,
        lambda _r: True,
        runner_factory=_ScriptedRunner,
    )
    res = engine.run(
        RunRequest(
            doc_p,
            view_p,
            tmp_path / "plan_done_hint",
            Settings(provider="ollama", model="qwen2.5-coder:7b"),
            allow_execution=True,
        ),
        "ollama",
        threading.Event(),
    )
    assert res.status == RunStatus.SUCCESS, res.reason
    # Request #3 is right after the text-only turn in PLAN
    req3_user_notes = [m["content"] for m in client.recorded_messages[2] if m["role"] == "user"]
    last_hint = req3_user_notes[-1]
    assert "finish_phase" in last_hint
    assert "submit_plan with" not in last_hint
    assert "Do not write tool results yourself" in last_hint
    # Tool result in Request #2 also contained next_step for finish_phase
    req2_tool_msgs = [m["content"] for m in client.recorded_messages[1] if m["role"] == "tool"]
    assert "finish_phase" in req2_tool_msgs[-1]


def test_generate_text_turn_names_next_missing_file_and_write_shape(
    tmp_path: Path, tiny_fixture_paths: tuple[Path, Path]
) -> None:
    doc_p, view_p = tiny_fixture_paths
    plan_payload = _valid_plan_for_tiny()
    client = _ScriptedClient(
        [
            ModelTurn(
                None,
                [_tc("sp1", "submit_plan", {"expected_revision": 0, "plan": plan_payload})],
                "tool_calls",
                Usage(10, 10, 0),
            ),
            ModelTurn(
                None,
                [
                    _tc(
                        "fp1",
                        "finish_phase",
                        {"phase": "PLAN", "summary": "plan ok", "blockers": []},
                    )
                ],
                "tool_calls",
                Usage(10, 10, 0),
            ),
            # Write first planned file (README.md), then emit text-only turn in GENERATE
            ModelTurn(
                None,
                [
                    _tc(
                        "wf_0",
                        "write_file",
                        {
                            "path": "README.md",
                            "content": "# T\nRun: app.py\nTest: pytest\n",
                            "expected_sha256": None,
                        },
                    )
                ],
                "tool_calls",
                Usage(20, 20, 0),
            ),
            ModelTurn(
                "I should write the Dockerfile next.",
                [],
                "stop",
                Usage(10, 10, 0),
            ),
            *[
                ModelTurn(
                    None,
                    [
                        _tc(
                            f"wf_{i}",
                            "write_file",
                            {"path": p, "content": c, "expected_sha256": None},
                        )
                    ],
                    "tool_calls",
                    Usage(20, 20, 0),
                )
                for i, (p, c) in enumerate(
                    [
                        ("Dockerfile", "FROM python:3.11-slim\n"),
                        ("requirements.txt", "pytest\n"),
                        ("app.py", "def add(a, b):\n    return a + b\n"),
                        ("tests/test_app.py", "from app import add\nassert add(1, 2) == 3\n"),
                        ("docs/traceability.csv", "ID,Files\nFR-1,app.py\nASR-1,app.py\n"),
                        ("docs/architecture-decisions.md", "# Decisions\nClean.\n"),
                    ],
                    start=1,
                )
            ],
            ModelTurn(
                None,
                [
                    _tc(
                        "ut1",
                        "update_todo",
                        {
                            "todo_id": "TODO-1",
                            "status": "done",
                            "evidence": ["app.py"],
                            "expected_revision": 1,
                        },
                    ),
                    _tc(
                        "ut2",
                        "update_todo",
                        {
                            "todo_id": "TODO-2",
                            "status": "done",
                            "evidence": ["tests/test_app.py"],
                            "expected_revision": 2,
                        },
                    ),
                ],
                "tool_calls",
                Usage(20, 20, 0),
            ),
            ModelTurn(
                None,
                [
                    _tc(
                        "fg1",
                        "finish_phase",
                        {"phase": "GENERATE", "summary": "ok", "blockers": []},
                    )
                ],
                "tool_calls",
                Usage(10, 10, 0),
            ),
            ModelTurn(
                None,
                [_tc("vi", "run_command", {"recipe": "PY_INSTALL", "timeout_seconds": 30})],
                "tool_calls",
                Usage(10, 10, 0),
            ),
            ModelTurn(
                None,
                [_tc("vt", "run_command", {"recipe": "PY_TEST", "timeout_seconds": 30})],
                "tool_calls",
                Usage(10, 10, 0),
            ),
            ModelTurn(
                None,
                [
                    _tc(
                        "fv1",
                        "finish_phase",
                        {"phase": "VERIFY", "summary": "ok", "blockers": []},
                    )
                ],
                "tool_calls",
                Usage(10, 10, 0),
            ),
        ]
    )
    engine = AgentEngine(
        lambda *_a: client,
        lambda _e: None,
        lambda _r: True,
        runner_factory=_ScriptedRunner,
    )
    res = engine.run(
        RunRequest(
            doc_p,
            view_p,
            tmp_path / "gen_next_hint",
            Settings(provider="ollama", model="qwen2.5-coder:14b"),
            allow_execution=True,
        ),
        "ollama",
        threading.Event(),
    )
    assert res.status == RunStatus.SUCCESS, res.reason
    # Recorded call index 4 (0:sp1, 1:fp1, 2:wf_0, 3:text-only, 4:wf_1) received the GENERATE hint
    req_after_text = client.recorded_messages[4]
    gen_user_notes = [m["content"] for m in req_after_text if m["role"] == "user"]
    hint = gen_user_notes[-1]
    assert "Dockerfile" in hint
    assert "write_file" in hint
    assert '"path": "Dockerfile"' in hint
    assert '"content"' in hint
    assert "omit expected_sha256" in hint


def test_prose_trailing_text_hint_quotes_leftover_snippet(
    tmp_path: Path, tiny_fixture_paths: tuple[Path, Path]
) -> None:
    doc_p, view_p = tiny_fixture_paths
    plan_payload = _valid_plan_for_tiny()
    bad_call_with_prose = (
        json.dumps(
            {"name": "submit_plan", "arguments": {"expected_revision": 0, "plan": plan_payload}}
        )
        + " That is my plan."
    )
    from agent_app.llm import _parse_response

    parsed_bad = _parse_response(
        type(
            "Resp",
            (),
            {
                "choices": [
                    type(
                        "Choice",
                        (),
                        {
                            "finish_reason": "stop",
                            "message": type(
                                "Msg", (), {"content": bad_call_with_prose, "tool_calls": []}
                            )(),
                        },
                    )()
                ],
                "usage": None,
            },
        )(),
        provider="ollama",
        allowed_tools={"submit_plan", "finish_phase"},
    )
    assert parsed_bad.calls == []
    assert parsed_bad.had_prose_tool_call is True

    scripted = _ScriptedClient(
        [
            parsed_bad,
            ModelTurn(
                None,
                [_tc("sp1", "submit_plan", {"expected_revision": 0, "plan": plan_payload})],
                "tool_calls",
                Usage(10, 10, 0),
            ),
            ModelTurn(
                None,
                [_tc("fp1", "finish_phase", {"phase": "PLAN", "summary": "ok", "blockers": []})],
                "tool_calls",
                Usage(10, 10, 0),
            ),
        ]
    )
    engine = AgentEngine(
        lambda *_a: scripted,
        lambda _e: None,
        lambda _r: False,
        runner_factory=_ScriptedRunner,
    )
    # Run finishes PLAN cleanly and halts in GENERATE once scripted turns exhaust
    res = engine.run(
        RunRequest(
            doc_p,
            view_p,
            tmp_path / "trailing_hint",
            Settings(provider="ollama", model="qwen2.5-coder:7b"),
        ),
        "ollama",
        threading.Event(),
    )
    assert res.status in (RunStatus.FAILED, RunStatus.PARTIAL)
    req2_notes = [m["content"] for m in scripted.recorded_messages[1] if m["role"] == "user"]
    assert "extra text after it: 'That is my plan.'" in req2_notes[-1]
    assert "Send only the JSON." in req2_notes[-1]


def test_local_empty_turn_limit_is_4_while_deepseek_stays_2(
    tmp_path: Path, tiny_fixture_paths: tuple[Path, Path]
) -> None:
    doc_p, view_p = tiny_fixture_paths
    plan_payload = _valid_plan_for_tiny()

    # 1. Ollama: 3 text-only turns followed by submit_plan + finish_phase + complete run -> SUCCESS
    ol_ok_turns = [
        ModelTurn("thinking 1", [], "stop", Usage(10, 5, 0)),
        ModelTurn("thinking 2", [], "stop", Usage(10, 5, 0)),
        ModelTurn("thinking 3", [], "stop", Usage(10, 5, 0)),
        ModelTurn(
            None,
            [_tc("sp1", "submit_plan", {"expected_revision": 0, "plan": plan_payload})],
            "tool_calls",
            Usage(10, 10, 0),
        ),
        ModelTurn(
            None,
            [_tc("fp1", "finish_phase", {"phase": "PLAN", "summary": "ok", "blockers": []})],
            "tool_calls",
            Usage(10, 10, 0),
        ),
        *[
            ModelTurn(
                None,
                [_tc(f"wf_{i}", "write_file", {"path": p, "content": c, "expected_sha256": None})],
                "tool_calls",
                Usage(20, 20, 0),
            )
            for i, (p, c) in enumerate(
                [
                    ("README.md", "# T\nRun: app.py\nTest: pytest\n"),
                    ("Dockerfile", "FROM python:3.11-slim\n"),
                    ("requirements.txt", "pytest\n"),
                    ("app.py", "def add(a, b):\n    return a + b\n"),
                    ("tests/test_app.py", "from app import add\nassert add(1, 2) == 3\n"),
                    ("docs/traceability.csv", "ID,Files\nFR-1,app.py\nASR-1,app.py\n"),
                    ("docs/architecture-decisions.md", "# Decisions\nClean.\n"),
                ]
            )
        ],
        ModelTurn(
            None,
            [
                _tc(
                    "ut1",
                    "update_todo",
                    {
                        "todo_id": "TODO-1",
                        "status": "done",
                        "evidence": ["app.py"],
                        "expected_revision": 1,
                    },
                ),
                _tc(
                    "ut2",
                    "update_todo",
                    {
                        "todo_id": "TODO-2",
                        "status": "done",
                        "evidence": ["tests/test_app.py"],
                        "expected_revision": 2,
                    },
                ),
            ],
            "tool_calls",
            Usage(20, 20, 0),
        ),
        ModelTurn(
            None,
            [_tc("fg1", "finish_phase", {"phase": "GENERATE", "summary": "ok", "blockers": []})],
            "tool_calls",
            Usage(10, 10, 0),
        ),
        ModelTurn(
            None,
            [_tc("vi", "run_command", {"recipe": "PY_INSTALL", "timeout_seconds": 30})],
            "tool_calls",
            Usage(10, 10, 0),
        ),
        ModelTurn(
            None,
            [_tc("vt", "run_command", {"recipe": "PY_TEST", "timeout_seconds": 30})],
            "tool_calls",
            Usage(10, 10, 0),
        ),
        ModelTurn(
            None,
            [_tc("fv1", "finish_phase", {"phase": "VERIFY", "summary": "ok", "blockers": []})],
            "tool_calls",
            Usage(10, 10, 0),
        ),
    ]
    e_ok = AgentEngine(
        lambda *_a: _ScriptedClient(ol_ok_turns),
        lambda _e: None,
        lambda _r: True,
        runner_factory=_ScriptedRunner,
    )
    r_ok = e_ok.run(
        RunRequest(
            doc_p,
            view_p,
            tmp_path / "ol_3_empty",
            Settings(provider="ollama", model="qwen2.5-coder:14b"),
            allow_execution=True,
        ),
        "ollama",
        threading.Event(),
    )
    assert r_ok.status == RunStatus.SUCCESS, r_ok.reason

    # 2. Ollama: 4 text-only turns -> stops with NO_PROGRESS mentioning 4
    ol_4_turns = [ModelTurn(f"text {i}", [], "stop", Usage(5, 5, 0)) for i in range(4)]
    e_ol4 = AgentEngine(
        lambda *_a: _ScriptedClient(ol_4_turns),
        lambda _e: None,
        lambda _r: False,
        runner_factory=_ScriptedRunner,
    )
    r_ol4 = e_ol4.run(
        RunRequest(
            doc_p,
            view_p,
            tmp_path / "ol_4_empty",
            Settings(provider="ollama", model="qwen2.5-coder:14b"),
        ),
        "ollama",
        threading.Event(),
    )
    assert r_ol4.status == RunStatus.FAILED
    assert "NO_PROGRESS" in r_ol4.reason
    assert "4" in r_ol4.reason

    # 3. DeepSeek: 2 text-only turns -> still stops with NO_PROGRESS mentioning 2
    ds_2_turns = [ModelTurn(f"text {i}", [], "stop", Usage(5, 5, 0)) for i in range(2)]
    e_ds2 = AgentEngine(
        lambda *_a: _ScriptedClient(ds_2_turns),
        lambda _e: None,
        lambda _r: False,
        runner_factory=_ScriptedRunner,
    )
    r_ds2 = e_ds2.run(
        RunRequest(doc_p, view_p, tmp_path / "ds_2_empty", Settings()),
        "sk-12345678",
        threading.Event(),
    )
    assert r_ds2.status == RunStatus.FAILED
    assert "NO_PROGRESS" in r_ds2.reason
    assert "2 consecutive turns" in r_ds2.reason
