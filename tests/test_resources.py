"""Tests for bundled prompt/schema resources and acceptance fixtures."""

from __future__ import annotations

import hashlib
import os
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator

from agent_app.errors import InputError
from agent_app.resources import load_prompt, load_schema


def test_load_prompts_and_schemas_independent_of_cwd(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    assert os.getcwd() == str(tmp_path)

    for name in ("plan", "generate", "verify"):
        text = load_prompt(name)
        assert "Architecture Code Agent" in text
        assert "Space Fractions" not in text

    arch_schema = load_schema("architecture")
    assert isinstance(arch_schema, dict)
    Draft202012Validator.check_schema(arch_schema)

    tools_schema = load_schema("tools")
    assert isinstance(tools_schema, list)
    assert len(tools_schema) == 10
    for item in tools_schema:
        Draft202012Validator.check_schema(item["function"]["parameters"])


def test_unknown_resource_rejected() -> None:
    with pytest.raises(InputError) as exc1:
        load_prompt("unknown")
    assert exc1.value.code == "RESOURCE_UNKNOWN"

    with pytest.raises(InputError) as exc2:
        load_schema("unknown")
    assert exc2.value.code == "RESOURCE_UNKNOWN"


def test_space_fractions_fixture_hashes(space_fractions_paths: tuple[Path, Path]) -> None:
    doc_path, views_path = space_fractions_paths
    doc_sha = hashlib.sha256(doc_path.read_bytes()).hexdigest()
    views_sha = hashlib.sha256(views_path.read_bytes()).hexdigest()
    assert doc_sha == "6855cebc7fe63f643172f9419540a0c8f74e5ee728766bc39006362734623e94"
    assert views_sha == "d8977790af9a015f26128021e89a76d60509923d424659fea95f9c91fc0da6e9"


def test_tiny_fixture_present(tiny_fixture_paths: tuple[Path, Path]) -> None:
    doc_path, views_path = tiny_fixture_paths
    assert doc_path.is_file()
    assert views_path.is_file()
    assert "@startuml" in views_path.read_text(encoding="utf-8")
