"""Shared pytest fixtures for Architecture Code Agent tests."""

from __future__ import annotations

from pathlib import Path

import pytest


@pytest.fixture(scope="session")
def repo_root() -> Path:
    return Path(__file__).resolve().parent.parent


@pytest.fixture(scope="session")
def space_fractions_paths(repo_root: Path) -> tuple[Path, Path]:
    base = repo_root / "examples" / "space_fractions"
    return base / "Architecture_Documentation.md", base / "Architecture_View.md"


@pytest.fixture(scope="session")
def tiny_fixture_paths(repo_root: Path) -> tuple[Path, Path]:
    base = repo_root / "examples" / "tiny"
    return base / "Architecture_Documentation.md", base / "Architecture_View.md"
