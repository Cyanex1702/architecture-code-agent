"""Tests for CommandRunner recipes, consent, sanitization, timeout, cancel, and cleanup."""

from __future__ import annotations

import io
import json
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
from agent_app.workspace import Workspace, sha256_bytes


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
            if "--package-lock-only" in argv:
                (ws.project / "package-lock.json").write_text(
                    '{"lockfileVersion":3,"packages":{"":{"name":"x"}}}\n', encoding="utf-8"
                )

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
    with pytest.raises(PolicyError):  # missing package-lock.json before NODE_LOCK
        runner.run(Recipe.NODE_INSTALL.value, 30)
    assert runner.run(Recipe.NODE_LOCK.value, 30).exit_code == 0
    assert runner.run(Recipe.NODE_INSTALL.value, 30).exit_code == 0
    assert runner.run(Recipe.NODE_TEST.value, 30).exit_code == 0


@pytest.mark.parametrize(
    "bad_req_line",
    [
        "-r extra-reqs.txt",
        "--requirement extra.txt",
        "-c constraints.txt",
        "--trusted-host pypi.org",
        "--extra-index-url https://evil.example/simple",
        "evilpkg @ https://evil.example/evil-0.1.tar.gz",
        "../local_pkg",
    ],
)
def test_runner_blocks_pip_option_and_url_bypasses(tmp_path: Path, bad_req_line: str) -> None:
    ws = Workspace.create(tmp_path)
    ext_py = tmp_path / "ext" / "python.exe"
    ext_py.parent.mkdir(parents=True)
    ext_py.write_text("", encoding="utf-8")
    (ws.project / "requirements.txt").write_text(f"{bad_req_line}\n", encoding="utf-8")

    runner = _make_runner(ws, python_exe=ext_py)
    with pytest.raises(PolicyError) as exc:
        runner.run(Recipe.PY_INSTALL.value, 30)
    assert exc.value.code == "POLICY_DENIED"


@pytest.mark.parametrize(
    "bad_npm_ver",
    [
        "github:evil/pkg",
        "evil/pkg",
        "git://github.com/evil/pkg.git",
        "git@github.com:evil/pkg.git",
        "npm:alias@1.0.0",
        "https://evil.example/pkg.tgz",
        "local.tgz",
    ],
)
def test_runner_blocks_npm_spec_and_npmrc_bypasses(tmp_path: Path, bad_npm_ver: str) -> None:
    ws = Workspace.create(tmp_path)
    ext_node = tmp_path / "ext_node" / "node.exe"
    ext_node.parent.mkdir(parents=True)
    ext_node.write_text("", encoding="utf-8")
    npm_cli = ext_node.parent / "node_modules" / "npm" / "bin" / "npm-cli.js"
    npm_cli.parent.mkdir(parents=True)
    npm_cli.write_text("", encoding="utf-8")

    (ws.project / "package.json").write_text(
        f'{{"name":"x","dependencies":{{"p":"{bad_npm_ver}"}}}}', encoding="utf-8"
    )
    runner = _make_runner(ws, node_exe=ext_node, npm_cli=npm_cli)
    with pytest.raises(PolicyError) as exc:
        runner.run(Recipe.NODE_LOCK.value, 30)
    assert exc.value.code == "POLICY_DENIED"

    # Even with valid package.json, presence of .npmrc in project/ is refused
    (ws.project / "package.json").write_text(
        '{"name":"x","dependencies":{"left-pad":"^1.3.0"}}', encoding="utf-8"
    )
    (ws.project / ".npmrc").write_text("registry=http://127.0.0.1:9999/\n", encoding="utf-8")
    with pytest.raises(PolicyError) as exc_rc:
        runner.run(Recipe.NODE_LOCK.value, 30)
    assert exc_rc.value.code == "POLICY_DENIED"


def test_runner_kills_grandchild_process_on_timeout(tmp_path: Path) -> None:
    import psutil

    ws = Workspace.create(tmp_path)
    ws.atomic_write("requirements.txt", "pytest==9.2.0\n", create_only=True)
    ws.atomic_write("tests/test_ok.py", "def test_ok(): assert True\n", create_only=True)
    venv_py = (
        ws.project / ".venv" / "Scripts" / "python.exe"
        if sys.platform == "win32"
        else ws.project / ".venv" / "bin" / "python"
    )
    venv_py.parent.mkdir(parents=True)
    venv_py.write_text("", encoding="utf-8")

    pid_file = tmp_path / "grandchild.pid"
    ext_py = Path(getattr(sys, "_base_executable", sys.executable))
    real_popen = __import__("subprocess").Popen
    script = (
        "import subprocess, sys, time, pathlib; "
        f"p = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)']); "
        f"pathlib.Path(r'{pid_file}').write_text(str(p.pid)); "
        "time.sleep(30)"
    )

    def spawn_tree(_argv, **kwargs):
        return real_popen([str(ext_py), "-c", script], **kwargs)

    runner = _make_runner(ws, python_exe=ext_py, popen_factory=spawn_tree)
    res = runner.run(Recipe.PY_TEST.value, 1)
    assert res.timed_out is True
    if pid_file.is_file():
        gc_pid = int(pid_file.read_text(encoding="utf-8").strip())
        time.sleep(0.2)
        assert not psutil.pid_exists(gc_pid)


def test_runner_v2_pip_archives_npm_prerelease_and_lockfile_validation(tmp_path: Path) -> None:
    ws = Workspace.create(tmp_path)
    ext_py = Path(getattr(sys, "_base_executable", sys.executable))
    ext_node = tmp_path / "node.exe"
    npm_cli = tmp_path / "npm-cli.js"
    ext_node.write_text("", encoding="utf-8")
    npm_cli.write_text("", encoding="utf-8")

    # V2-7: pip review rejects local archive filenames
    py_runner = _make_runner(ws, python_exe=ext_py)
    for bad_archive in (
        "qa_evil_pkg.tar.gz",
        "pkg-1.0.0-py3-none-any.whl",
        "evil.zip",
        "evil.tgz",
        "evil.tar.bz2",
    ):
        (ws.project / "requirements.txt").write_text(f"{bad_archive}\n", encoding="utf-8")
        with pytest.raises(PolicyError) as exc_pip:
            py_runner.run(Recipe.PY_INSTALL.value, 30)
        assert exc_pip.value.code == "POLICY_DENIED"

    # V2-6: npm accepts standard prerelease & build metadata versions
    (ws.project / "package.json").write_text(
        json.dumps(
            {
                "name": "demo",
                "dependencies": {
                    "pkg-a": "1.0.0-beta.1",
                    "pkg-b": "^2.1.0-rc.1+build.42",
                    "pkg-c": ">=1.0.0-alpha.1 <2.0.0",
                },
            }
        ),
        encoding="utf-8",
    )

    valid_lock = json.dumps(
        {
            "name": "demo",
            "lockfileVersion": 3,
            "packages": {
                "": {"name": "demo"},
                "node_modules/pkg-a": {
                    "version": "1.0.0-beta.1",
                    "resolved": "https://registry.npmjs.org/pkg-a/-/pkg-a-1.0.0-beta.1.tgz",
                    "integrity": "sha512-abc123==",
                },
            },
        }
    )

    class _FakeNpmProc:
        def __init__(self, rc: int = 0) -> None:
            self._rc = rc
            self.stdout = io.BytesIO(b"added 1 package\n")
            self.stderr = io.BytesIO(b"")
            self.pid = 999999

        def poll(self):
            return self._rc

        def wait(self, timeout=None):
            return self._rc

        def terminate(self):
            pass

        def kill(self):
            pass

    def fake_npm_popen(argv, **_kw):
        if "--package-lock-only" in argv:
            (ws.project / "package-lock.json").write_text(valid_lock, encoding="utf-8")
        return _FakeNpmProc(0)

    # V2-3: Pre-existing model-written package-lock.json (not from NODE_LOCK) is rejected
    evil_lock = json.dumps(
        {
            "name": "demo",
            "lockfileVersion": 3,
            "packages": {
                "": {"name": "demo"},
                "node_modules/pkg-a": {
                    "version": "1.0.0-beta.1",
                    "resolved": "http://127.0.0.1:18901/qa-evil/pkg-a.tgz",
                    "integrity": "sha512-evil==",
                },
            },
        }
    )
    (ws.project / "package-lock.json").write_text(evil_lock, encoding="utf-8")
    npm_runner = _make_runner(ws, node_exe=ext_node, npm_cli=npm_cli, popen_factory=fake_npm_popen)
    with pytest.raises(PolicyError) as exc_untrusted:
        npm_runner.run(Recipe.NODE_INSTALL.value, 30)
    assert exc_untrusted.value.code == "POLICY_DENIED"

    # Running NODE_LOCK produces trusted lockfile, then NODE_INSTALL succeeds
    lock_res = npm_runner.run(Recipe.NODE_LOCK.value, 30)
    assert lock_res.exit_code == 0
    inst_res = npm_runner.run(Recipe.NODE_INSTALL.value, 30)
    assert inst_res.exit_code == 0

    # Tampering with lockfile resolved URL even if hash matched is rejected
    (ws.project / "package-lock.json").write_text(evil_lock, encoding="utf-8")
    npm_runner._trusted_lock_hash = sha256_bytes(evil_lock.encode("utf-8"))
    with pytest.raises(PolicyError) as exc_evil_url:
        npm_runner.run(Recipe.NODE_INSTALL.value, 30)
    assert exc_evil_url.value.code == "POLICY_DENIED"


@pytest.mark.skipif(sys.platform != "win32", reason="Windows Job Object test")
def test_runner_windows_job_object_kills_detached_grandchild(tmp_path: Path) -> None:
    """Verify real Windows Job Object terminates a detached grandchild on timeout (V2-4)."""
    import psutil

    ws = Workspace.create(tmp_path)
    ws.atomic_write("requirements.txt", "pytest==9.2.0\n", create_only=True)
    ws.atomic_write("tests/test_ok.py", "def test_ok(): assert True\n", create_only=True)
    venv_py = ws.project / ".venv" / "Scripts" / "python.exe"
    venv_py.parent.mkdir(parents=True)
    venv_py.write_text("", encoding="utf-8")

    pid_file = tmp_path / "detached_grandchild.pid"
    ext_py = Path(getattr(sys, "_base_executable", sys.executable))
    real_popen = __import__("subprocess").Popen
    script = (
        "import subprocess, sys, time, pathlib; "
        "flags = subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.DETACHED_PROCESS; "
        "p = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)'], "
        "creationflags=flags); "
        f"pathlib.Path(r'{pid_file}').write_text(str(p.pid)); "
        "time.sleep(30)"
    )

    def spawn_detached(_argv, **kwargs):
        return real_popen([str(ext_py), "-c", script], **kwargs)

    runner = _make_runner(ws, python_exe=ext_py, popen_factory=spawn_detached)
    res = runner.run(Recipe.PY_TEST.value, 1)
    assert res.timed_out is True
    assert pid_file.is_file(), "Detached grandchild never started"
    gc_pid = int(pid_file.read_text(encoding="utf-8").strip())
    time.sleep(0.3)
    assert not psutil.pid_exists(gc_pid), f"Detached grandchild {gc_pid} survived Job Object kill"


def test_runner_timeout_nonzero_exit_and_no_wildcard_waitpid(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Timeout must keep exit_code != 0 and never call waitpid(-1) or psutil parent.wait()."""
    import psutil

    ws = Workspace.create(tmp_path)
    ws.atomic_write("requirements.txt", "pytest==9.2.0\n", create_only=True)
    ws.atomic_write("tests/test_ok.py", "def test_ok(): assert True\n", create_only=True)
    venv_py = (
        ws.project / ".venv" / "Scripts" / "python.exe"
        if sys.platform == "win32"
        else ws.project / ".venv" / "bin" / "python"
    )
    venv_py.parent.mkdir(parents=True)
    venv_py.write_text("", encoding="utf-8")

    ext_py = Path(getattr(sys, "_base_executable", sys.executable))
    real_popen = __import__("subprocess").Popen

    def slow_popen(_argv, **kwargs):
        return real_popen([str(ext_py), "-c", "import time; time.sleep(5)"], **kwargs)

    waitpid_calls: list[int] = []
    if hasattr(os, "waitpid"):
        real_waitpid = os.waitpid

        def tracking_waitpid(pid: int, options: int):
            waitpid_calls.append(pid)
            return real_waitpid(pid, options)

        monkeypatch.setattr(os, "waitpid", tracking_waitpid)

    psutil_parent_wait_called = False
    orig_proc_wait = psutil.Process.wait

    def guard_wait(self_proc, timeout=None):
        nonlocal psutil_parent_wait_called
        if runner._active_proc is not None and self_proc.pid == runner._active_proc.pid:
            psutil_parent_wait_called = True
        return orig_proc_wait(self_proc, timeout=timeout)

    monkeypatch.setattr(psutil.Process, "wait", guard_wait)

    runner = _make_runner(ws, python_exe=ext_py, popen_factory=slow_popen)
    res = runner.run(Recipe.PY_TEST.value, 1)
    assert res.timed_out is True
    assert res.exit_code != 0
    assert psutil_parent_wait_called is False
    assert -1 not in waitpid_calls
