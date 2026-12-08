"""Tests for launcher --self-test and packaging configuration integrity."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest


def test_launcher_self_test_in_source_mode(repo_root: Path, tmp_path: Path) -> None:
    report_path = tmp_path / "self_test.json"
    proc = subprocess.run(
        [sys.executable, str(repo_root / "launcher.py"), "--self-test", str(report_path)],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    data = json.loads(report_path.read_text(encoding="utf-8"))
    assert data["ok"] is True
    assert data["checks"]["resources"] == "ok"
    assert data["checks"]["preprocess"] == "ok"


def test_packaging_files_and_workflows_exist(repo_root: Path) -> None:
    assert (repo_root / "ArchitectureCodeAgent.spec").is_file()
    assert (repo_root / "scripts" / "build.ps1").is_file()
    assert (repo_root / "scripts" / "smoke.ps1").is_file()
    assert (repo_root / "scripts" / "live_smoke.py").is_file()
    ci_yml = (repo_root / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    win_yml = (repo_root / ".github" / "workflows" / "windows-build.yml").read_text(
        encoding="utf-8"
    )
    assert "3d3c42e5aac5ba805825da76410c181273ba90b1" in ci_yml
    assert "if-no-files-found: error" in win_yml


def test_spec_excludes_pytest_and_dev_packages(repo_root: Path) -> None:
    spec_text = (repo_root / "ArchitectureCodeAgent.spec").read_text(encoding="utf-8")
    for excluded_pkg in ("_pytest", "pytest", "pytest_cov", "coverage", "pluggy"):
        assert f'"{excluded_pkg}"' in spec_text

    pyz_toc = repo_root / "build" / "ArchitectureCodeAgent" / "PYZ-00.toc"
    if pyz_toc.is_file():
        toc_text = pyz_toc.read_text(encoding="utf-8", errors="replace")
        assert "'_pytest'" not in toc_text
        assert "'_pytest." not in toc_text


def test_launcher_self_test_handles_headless_linux_and_fails_on_windows_tk_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import tkinter as tk

    import launcher

    def _raise_tcl() -> tk.Tk:
        raise tk.TclError("no display name and no $DISPLAY environment variable")

    monkeypatch.setattr(launcher.tk, "Tk", _raise_tcl)
    monkeypatch.delenv("DISPLAY", raising=False)
    monkeypatch.delenv("WAYLAND_DISPLAY", raising=False)

    # Headless Linux CI skips Tk check cleanly while running all other self-tests
    monkeypatch.setattr(launcher.sys, "platform", "linux")
    linux_report = tmp_path / "linux_self_test.json"
    assert launcher._run_self_test(linux_report) == 0
    linux_data = json.loads(linux_report.read_text(encoding="utf-8"))
    assert linux_data["ok"] is True
    assert linux_data["checks"]["tk_version"] == "skipped_headless"
    assert linux_data["checks"]["resources"] == "ok"
    assert linux_data["checks"]["preprocess"] == "ok"

    # Windows MUST still fail if Tk cannot initialize
    monkeypatch.setattr(launcher.sys, "platform", "win32")
    win_report = tmp_path / "win_self_test.json"
    assert launcher._run_self_test(win_report) == 1
    win_data = json.loads(win_report.read_text(encoding="utf-8"))
    assert win_data["ok"] is False
    assert "TclError" in win_data["checks"]["error"]
