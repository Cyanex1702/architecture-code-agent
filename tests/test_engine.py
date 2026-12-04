"""End-to-end scripted AgentEngine tests covering repair, premature finish, denial, and cancel."""

from __future__ import annotations

import json
import threading
from pathlib import Path

from agent_app.engine import AgentEngine
from agent_app.models import ModelTurn, RunRequest, RunStatus, Settings, ToolCall, Usage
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
                            "content": "# T\nRun & Test\n",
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
                    {"path": "README.md", "content": "# T\nRun & Test\n", "expected_sha256": None},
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
