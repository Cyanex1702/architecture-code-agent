"""Tests for launcher --self-test and packaging configuration integrity."""

from __future__ import annotations

import json
import tkinter as tk
from pathlib import Path

import pytest

import launcher


def test_launcher_self_test_in_source_mode(tmp_path: Path) -> None:
    try:
        probe_tk = tk.Tk()
        probe_tk.withdraw()
        probe_tk.destroy()
    except tk.TclError as exc:
        pytest.skip(f"Tk display unavailable in headless environment: {exc}")

    report_path = tmp_path / "self_test.json"
    rc = launcher._run_self_test(report_path)
    assert rc == 0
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
