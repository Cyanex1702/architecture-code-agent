"""Tests for bundled prompt/schema resources and acceptance fixtures."""

from __future__ import annotations

import hashlib
import os
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator

from agent_app.errors import InputError
from agent_app.plan import PlanStore
from agent_app.preprocess import preprocess
from agent_app.resources import (
    load_generate_prompt,
    load_plan_example,
    load_plan_prompt,
    load_prompt,
    load_schema,
)
from agent_app.workspace import Workspace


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


def test_plan_example_is_valid_and_deepseek_prompt_hash_unchanged(tmp_path: Path) -> None:
    # 1. Golden DeepSeek PLAN prompt stays byte-identical to v5
    ds_prompt = load_plan_prompt("deepseek")
    assert ds_prompt == load_prompt("plan")
    assert (
        hashlib.sha256(ds_prompt.encode("utf-8")).hexdigest()
        == "50c76603019524d895792f5f145ab77841570825fb057e6e1c32ce1a9364f92b"
    )

    # 2. Ollama prompt contains LOCAL-MODEL RULES + worked example
    ollama_prompt = load_plan_prompt("ollama")
    assert "LOCAL-MODEL RULES" in ollama_prompt
    assert '"expected_revision": 0' in ollama_prompt

    # 3. Worked example validates against submit_plan schema AND PlanStore.replace
    ex = load_plan_example()
    tools = load_schema("tools")
    submit_schema = next(
        t["function"]["parameters"] for t in tools if t["function"]["name"] == "submit_plan"
    )
    Draft202012Validator(submit_schema).validate(ex)

    doc_text = (
        "# Example Spec\n"
        "REQ-1: Serve core endpoint.\n"
        "REQ-2: External cloud gateway integration.\n"
        "line 3\nline 4\nline 5\n"
    )
    views_text = "# Views\n```plantuml\n@startuml\n[App] --> [DB]\n@enduml\n```\n"
    arch = preprocess(doc_text, views_text)
    ws = Workspace.create(tmp_path)
    store = PlanStore(ws, arch)
    stored = store.replace(ex["plan"], ex["expected_revision"])
    assert stored["revision"] == 1


def test_generate_prompt_local_example_and_deepseek_unchanged() -> None:
    import json

    assert load_generate_prompt("deepseek") == load_prompt("generate")
    ollama_gen = load_generate_prompt("ollama")
    assert "LOCAL-MODEL RULES (GENERATE)" in ollama_gen
    assert "write_file" in ollama_gen
    example_line = [ln for ln in ollama_gen.splitlines() if ln.strip().startswith('{"path":')][0]
    example_args = json.loads(example_line)
    assert "expected_sha256" not in example_args
    tools = load_schema("tools")
    wf_schema = next(
        t["function"]["parameters"] for t in tools if t["function"]["name"] == "write_file"
    )
    Draft202012Validator(wf_schema).validate(example_args)
