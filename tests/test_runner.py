"""Tests for CommandRunner recipes, consent, sanitization, timeout, cancel, and cleanup."""

from __future__ import annotations

import io
import os
import sys
import threading
import time
from pathlib import Path

import pytest

from agent_app.errors import PolicyError
from agent_app.events import Redactor
from agent_app.models import ApprovalRequest
from agent_app.runner import CommandRunner, Recipe
from agent_app.workspace import Workspace


def _make_runner(
    ws: Workspace,
    *,
    allow_execution: bool = True,
    approve=None,
    popen_factory=None,
    python_exe: Path | None = None,
    node_exe: Path | None = None,
    npm_cli: Path | None = None,
    cancel: threading.Event | None = None,
    secrets: list[str] | None = None,
):
    return CommandRunner(
        ws,
        cancel or threading.Event(),
        approve or (lambda _req: True),
        lambda _ev: None,
        Redactor(secrets or []),
        allow_execution=allow_execution,
        python_executable=python_exe,
        node_executable=node_exe,
        npm_cli_js=npm_cli,
        popen_factory=popen_factory,
    )


def test_runner_denial_and_no_repeat_prompt(tmp_path: Path) -> None:
    ws = Workspace.create(tmp_path)
    ws.atomic_write("requirements.txt", "pytest==9.2.0\n", create_only=True)
    fake_py = tmp_path / "ext" / "python.exe"
    fake_py.parent.mkdir(parents=True)
    fake_py.write_text("", encoding="utf-8")

    # Execution disabled -> skipped without calling approve
    calls = 0

    def counting_approve(_req: ApprovalRequest) -> bool:
        nonlocal calls
        calls += 1
        return False

    r_off = _make_runner(ws, allow_execution=False, approve=counting_approve, python_exe=fake_py)
    res0 = r_off.run(Recipe.PY_INSTALL.value, 60)
    assert res0.skipped is True
    assert res0.exit_code != 0
    assert calls == 0

    # Execution enabled, user denies -> approve called once for this hash, never repeated
    r_on = _make_runner(ws, allow_execution=True, approve=counting_approve, python_exe=fake_py)
    res1 = r_on.run(Recipe.PY_INSTALL.value, 60)
    res2 = r_on.run(Recipe.PY_INSTALL.value, 60)
    assert res1.skipped is True
    assert res2.skipped is True
    assert calls == 1


def test_runner_rejects_unsafe_requirements_and_untrusted_interpreter(tmp_path: Path) -> None:
    ws = Workspace.create(tmp_path)
    # Untrusted interpreter inside project/ is excluded from available_recipes
    local_py = ws.project / "python.exe"
    local_py.write_text("", encoding="utf-8")
    r_bad_bin = _make_runner(ws, python_exe=local_py, node_exe=local_py)
    assert r_bad_bin.available_recipes() == []

    # Unsafe requirements.txt rejected
    ext_py = tmp_path / "ext" / "python.exe"
    ext_py.parent.mkdir(parents=True)
    ext_py.write_text("", encoding="utf-8")
    ws.atomic_write("requirements.txt", "git+https://example.com/pkg.git\n", create_only=True)
    runner = _make_runner(ws, python_exe=ext_py)
    with pytest.raises(PolicyError) as exc:
        runner.run(Recipe.PY_INSTALL.value, 30)
    assert exc.value.code == "POLICY_DENIED"


def test_runner_fake_popen_sanitized_env_and_redaction(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ws = Workspace.create(tmp_path)
    ws.atomic_write("requirements.txt", "pytest==9.2.0\n", create_only=True)
    ext_py = tmp_path / "ext" / "python.exe"
    ext_py.parent.mkdir(parents=True)
    ext_py.write_text("", encoding="utf-8")

    monkeypatch.setenv("DEEPSEEK_API_KEY", "sk-topsecret-99999999")
    monkeypatch.setenv("PYTHONPATH", "C:\\evil")

    captured: list[tuple[list[str], dict]] = []

    class FakeProc:
        def __init__(self, argv, **kwargs) -> None:
            captured.append((argv, kwargs))
            self.pid = 0
            self.stdout = io.BytesIO(b"hello sk-topsecret-99999999\n1 passed\n")
            self.stderr = io.BytesIO(b"")

        def poll(self):
            return 0

        def kill(self):
            pass

    runner = _make_runner(
        ws,
        python_exe=ext_py,
        popen_factory=FakeProc,
        secrets=["sk-topsecret-99999999"],
    )
    res = runner.run(Recipe.PY_INSTALL.value, 30)
    assert res.exit_code == 0
    assert not res.skipped
    assert "sk-topsecret-99999999" not in res.stdout_tail
    assert "[REDACTED]" in res.stdout_tail

    argv, kwargs = captured[-1]
    assert kwargs["shell"] is False
    assert kwargs["cwd"] == str(ws.project)
    assert "DEEPSEEK_API_KEY" not in kwargs["env"]
    assert "PYTHONPATH" not in kwargs["env"]
    assert "-m" in argv and "pip" in argv


def test_runner_timeout_and_cancel_with_real_benign_process(tmp_path: Path) -> None:
    ws = Workspace.create(tmp_path)
    ws.atomic_write("requirements.txt", "pytest==9.2.0\n", create_only=True)
    ws.atomic_write("tests/test_ok.py", "def test_ok(): assert True\n", create_only=True)
    # Create fake .venv python path pointing to real current non-frozen python for isolated test
    venv_py = (
        ws.project / ".venv" / "Scripts" / "python.exe"
        if sys.platform == "win32"
        else ws.project / ".venv" / "bin" / "python"
    )
    venv_py.parent.mkdir(parents=True)
    venv_py.write_text("", encoding="utf-8")

    ext_py = Path(getattr(sys, "_base_executable", sys.executable))
    # Use a fake popen that spawns a benign sleeping python process to test timeout + kill
    real_popen = __import__("subprocess").Popen

    def slow_popen(_argv, **kwargs):
        return real_popen([str(ext_py), "-c", "import time; time.sleep(5)"], **kwargs)

    runner = _make_runner(ws, python_exe=ext_py, popen_factory=slow_popen)
    res_to = runner.run(Recipe.PY_TEST.value, 1)
    assert res_to.timed_out is True
    assert res_to.exit_code != 0

    # Cancel test
    cancel = threading.Event()

    def cancel_soon() -> None:
        time.sleep(0.15)
        cancel.set()

    t = threading.Thread(target=cancel_soon, daemon=True)
    t.start()
    runner_c = _make_runner(ws, python_exe=ext_py, popen_factory=slow_popen, cancel=cancel)
    res_c = runner_c.run(Recipe.PY_TEST.value, 10)
    t.join(timeout=2.0)
    assert res_c.cancelled is True
    _ = os.environ


def test_runner_node_recipes_and_validation_errors(tmp_path: Path) -> None:
    ws = Workspace.create(tmp_path)
    ext_node = tmp_path / "ext_node" / "node.exe"
    ext_node.parent.mkdir(parents=True)
    ext_node.write_text("", encoding="utf-8")
    npm_cli = ext_node.parent / "node_modules" / "npm" / "bin" / "npm-cli.js"
    npm_cli.parent.mkdir(parents=True)
    npm_cli.write_text("", encoding="utf-8")

    class OkProc:
        def __init__(self, argv, **_kw) -> None:
            self.argv = argv
            self.pid = 0
            self.stdout = io.BytesIO(b"pass 3\n")
            self.stderr = io.BytesIO(b"")

        def poll(self):
            return 0

        def kill(self):
            pass

    runner = _make_runner(ws, node_exe=ext_node, npm_cli=npm_cli, popen_factory=OkProc)
    assert {
        Recipe.NODE_LOCK.value,
        Recipe.NODE_INSTALL.value,
        Recipe.NODE_TEST.value,
    }.issubset(set(runner.available_recipes()))

    # Unknown recipe rejected
    with pytest.raises(PolicyError):
        runner.run("UNKNOWN_RECIPE", 10)

    # NODE_LOCK / NODE_TEST fail before package.json exists
    with pytest.raises(PolicyError):
        runner.run(Recipe.NODE_LOCK.value, 10)

    # Unsafe npm dep rejected
    ws.atomic_write(
        "package.json",
        (
            '{"name":"x","dependencies":{"bad":"git+https://evil/repo.git"},'
            '"scripts":{"test":"node --test"}}'
        ),
        create_only=True,
    )
    with pytest.raises(PolicyError) as exc_dep:
        runner.run(Recipe.NODE_LOCK.value, 10)
    assert exc_dep.value.code == "POLICY_DENIED"

    # Valid package.json + lock + test
    p_sha = ws.snapshot()["files"]["package.json"]["sha256"]
    ws.atomic_write(
        "package.json",
        '{"name":"x","dependencies":{},"scripts":{"test":"node --test"}}',
        expected_sha256=p_sha,
    )
    assert runner.run(Recipe.NODE_LOCK.value, 30).exit_code == 0
    with pytest.raises(PolicyError):  # missing package-lock.json
        runner.run(Recipe.NODE_INSTALL.value, 30)
    ws.atomic_write("package-lock.json", '{"lockfileVersion":3}\n', create_only=True)
    assert runner.run(Recipe.NODE_INSTALL.value, 30).exit_code == 0
    assert runner.run(Recipe.NODE_TEST.value, 30).exit_code == 0
