"""Tests for launcher --self-test and packaging configuration integrity."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path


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
