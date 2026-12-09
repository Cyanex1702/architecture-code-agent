"""Tests for headless CLI parsing, preprocessing, consent, exit mapping, and SIGINT."""

from __future__ import annotations

import json
import signal
import subprocess
import sys
import threading
from decimal import Decimal
from pathlib import Path

import pytest

from agent_app.cli import cli_approve, main, parse_args
from agent_app.models import ApprovalRequest, RunRequest, RunResult, RunStatus, Usage


def test_cli_help_and_invalid_args() -> None:
    rc_help = main(["--help"])
    assert rc_help == 0

    rc_bad = main(["unknown-cmd"])
    assert rc_bad == 2


def test_cli_preprocess_offline(
    tmp_path: Path, space_fractions_paths: tuple[Path, Path], capsys: pytest.CaptureFixture[str]
) -> None:
    doc_p, view_p = space_fractions_paths
    rc = main(["preprocess", "--doc", str(doc_p), "--views", str(view_p), "--out", str(tmp_path)])
    assert rc == 0
    out = json.loads(capsys.readouterr().out)
    assert out["status"] == "PREPROCESS_OK"
    assert set(out["requirements"]) == {"FR-1", "NFR-1", "ASR-1", "ASR-2"}
    assert out["diagrams"] == 13
    run_root = Path(out["root"])
    assert (run_root / ".agent" / "architecture.json").is_file()
    assert (run_root / "RUN_REPORT.md").is_file()


def test_cli_requires_consent_and_key(
    tmp_path: Path,
    tiny_fixture_paths: tuple[Path, Path],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    doc_p, view_p = tiny_fixture_paths
    # Missing --accept-remote-processing
    rc_no_consent = main(
        ["run", "--doc", str(doc_p), "--views", str(view_p), "--out", str(tmp_path)]
    )
    assert rc_no_consent == 2

    # Missing key in non-interactive mode
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    monkeypatch.setattr("agent_app.cli.load_key", lambda **_kw: None, raising=False)
    monkeypatch.setattr(
        "agent_app.cli.resolve_key",
        lambda *_a, **_kw: (_ for _ in ()).throw(
            __import__("agent_app.errors", fromlist=["InputError"]).InputError(
                "AUTH_MISSING", "missing"
            )
        ),
    )
    monkeypatch.setattr(sys.stdin, "isatty", lambda: False)
    rc_no_key = main(
        [
            "run",
            "--doc",
            str(doc_p),
            "--views",
            str(view_p),
            "--out",
            str(tmp_path),
            "--accept-remote-processing",
        ]
    )
    assert rc_no_key == 2


@pytest.mark.parametrize(
    ("status", "expected_rc"),
    [
        (RunStatus.SUCCESS, 0),
        (RunStatus.PARTIAL, 3),
        (RunStatus.FAILED, 4),
        (RunStatus.CANCELLED, 130),
    ],
)
def test_cli_run_exit_code_mapping_and_sigint(
    tmp_path: Path,
    tiny_fixture_paths: tuple[Path, Path],
    status: RunStatus,
    expected_rc: int,
    capsys: pytest.CaptureFixture[str],
) -> None:
    doc_p, view_p = tiny_fixture_paths
    prev_sig = signal.getsignal(signal.SIGINT)

    class FakeEngine:
        def run(self, req, key, cancel):
            assert key == "sk-cli-secret-1234"
            assert req.settings.max_calls == 15
            return RunResult(
                status=status,
                root=tmp_path / "run-fake",
                reason="simulated sk-cli-secret-1234",
                usage=Usage(10, 5, 0),
                estimated_cost_usd=Decimal("0.001"),
            )

    rc = main(
        [
            "run",
            "--doc",
            str(doc_p),
            "--views",
            str(view_p),
            "--out",
            str(tmp_path),
            "--accept-remote-processing",
            "--max-calls",
            "15",
        ],
        engine_factory=lambda: FakeEngine(),
        key_resolver=lambda: "sk-cli-secret-1234",
    )
    assert rc == expected_rc
    assert signal.getsignal(signal.SIGINT) == prev_sig
    captured = capsys.readouterr()
    assert "sk-cli-secret-1234" not in captured.out
    assert "sk-cli-secret-1234" not in captured.err


def test_cli_approve_noninteractive_denies(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys.stdin, "isatty", lambda: False)
    req = ApprovalRequest("PY_TEST", ["pytest", "-q"], tmp_path, "abc", "Not a sandbox")
    assert cli_approve(req) is False


def test_python_m_agent_app_help_subprocess() -> None:
    proc = subprocess.run(
        [sys.executable, "-m", "agent_app", "--help"],
        capture_output=True,
        text=True,
        timeout=15,
        check=False,
    )
    assert proc.returncode == 0
    assert "preprocess" in proc.stdout
    _ = parse_args(["preprocess", "--doc", "a.md", "--views", "b.md", "--out", "."])


def test_dunder_main_dispatches_cli_and_gui(monkeypatch: pytest.MonkeyPatch) -> None:
    import agent_app.__main__ as dunder_main
    from agent_app import gui

    monkeypatch.setattr(sys, "argv", ["agent_app", "--help"])
    assert dunder_main.main() == 0

    monkeypatch.setattr(sys, "argv", ["agent_app"])
    monkeypatch.setattr(gui, "launch", lambda: 0)
    assert dunder_main.main() == 0


def test_cli_loop_cap_scale_flag_and_env_validation(
    tmp_path: Path,
    tiny_fixture_paths: tuple[Path, Path],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    doc_p, view_p = tiny_fixture_paths
    seen_scales: list[float] = []

    class FakeEngine:
        def run(self, req: RunRequest, _key: str, _cancel: threading.Event) -> RunResult:
            seen_scales.append(req.settings.loop_cap_scale)
            return RunResult(
                RunStatus.SUCCESS, tmp_path / "run-1", "ok", Usage(1, 1, 0), Decimal(0)
            )

    # 1. Explicit CLI flag wins over AGENT_LOOP_CAP_SCALE
    monkeypatch.setenv("AGENT_LOOP_CAP_SCALE", "2.5")
    rc = main(
        [
            "run",
            "--doc",
            str(doc_p),
            "--views",
            str(view_p),
            "--out",
            str(tmp_path),
            "--accept-remote-processing",
            "--loop-cap-scale",
            "4.0",
        ],
        engine_factory=lambda: FakeEngine(),
        key_resolver=lambda: "sk-12345678",
    )
    assert rc == 0
    assert seen_scales[-1] == 4.0
    assert "caps=32/128/80" in capsys.readouterr().err

    # 2. Invalid env or CLI scale returns exit code 2
    monkeypatch.setenv("AGENT_LOOP_CAP_SCALE", "abc")
    rc_bad_env = main(
        [
            "run",
            "--doc",
            str(doc_p),
            "--views",
            str(view_p),
            "--out",
            str(tmp_path),
            "--accept-remote-processing",
        ],
        engine_factory=lambda: FakeEngine(),
        key_resolver=lambda: "sk-12345678",
    )
    assert rc_bad_env == 2

    monkeypatch.delenv("AGENT_LOOP_CAP_SCALE", raising=False)
    rc_bad_cli = main(
        [
            "run",
            "--doc",
            str(doc_p),
            "--views",
            str(view_p),
            "--out",
            str(tmp_path),
            "--accept-remote-processing",
            "--loop-cap-scale",
            "11",
        ],
        engine_factory=lambda: FakeEngine(),
        key_resolver=lambda: "sk-12345678",
    )
    assert rc_bad_cli == 2


def test_target_mode_defaults_to_desktop_and_cli_override(
    tmp_path: Path,
    tiny_fixture_paths: tuple[Path, Path],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    doc_p, view_p = tiny_fixture_paths
    from agent_app.models import Settings

    monkeypatch.setattr("agent_app.cli.load_settings", lambda: Settings())
    seen_targets: list[str] = []

    class FakeEngine:
        def run(self, req: RunRequest, _key: str, _cancel: object) -> RunResult:
            seen_targets.append(req.settings.target_mode)
            return RunResult(
                status=RunStatus.SUCCESS,
                root=tmp_path,
                reason="ok",
                usage=Usage(1, 1, 0),
                estimated_cost_usd=Decimal("0.0001"),
            )

    rc1 = main(
        [
            "run",
            "--doc",
            str(doc_p),
            "--views",
            str(view_p),
            "--out",
            str(tmp_path),
            "--accept-remote-processing",
        ],
        engine_factory=lambda: FakeEngine(),
        key_resolver=lambda: "sk-12345678",
    )
    assert rc1 == 0
    assert seen_targets[-1] == "desktop"

    rc2 = main(
        [
            "run",
            "--doc",
            str(doc_p),
            "--views",
            str(view_p),
            "--out",
            str(tmp_path),
            "--accept-remote-processing",
            "--target-mode",
            "auto",
        ],
        engine_factory=lambda: FakeEngine(),
        key_resolver=lambda: "sk-12345678",
    )
    assert rc2 == 0
    assert seen_targets[-1] == "auto"
