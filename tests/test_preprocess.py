"""Tests for deterministic Markdown preprocessing and Appendix A validation."""

from __future__ import annotations

from pathlib import Path

import pytest

from agent_app.errors import InputError
from agent_app.preprocess import preprocess, source_excerpt, validate_architecture


def test_space_fractions_preprocessing(space_fractions_paths: tuple[Path, Path]) -> None:
    doc_path, views_path = space_fractions_paths
    doc_text = doc_path.read_text(encoding="utf-8")
    views_text = views_path.read_text(encoding="utf-8")

    arch = preprocess(
        doc_text,
        views_text,
        doc_filename=doc_path.name,
        views_filename=views_path.name,
    )
    validate_architecture(arch)

    req_ids = [r["id"] for r in arch["requirements"]]
    assert set(req_ids) == {"FR-1", "NFR-1", "ASR-1", "ASR-2"}

    comp_names = {c["name"] for c in arch["components"]}
    assert {"GameComponent", "QuestionComponent", "UserComponent", "AdminComponent"}.issubset(
        comp_names
    )

    frefs = {f["path"]: f for f in arch["file_references"]}
    assert frefs["sql/question_ddl.sql"]["status"] == "referenced_only"
    assert frefs["openapi.yaml"]["status"] == "provided_inline"
    assert frefs["internal.proto"]["status"] == "provided_inline"

    warn_codes = {w["code"] for w in arch["warnings"]}
    assert "TRACEABILITY_GAP" in warn_codes  # ASR-2 omitted from traceability table
    assert "CONFLICTING_SLO" in warn_codes  # 99.99% vs 1% error budget
    assert "BLANK_TEST_MATRIX" in warn_codes
    assert "DUPLICATE_ARTIFACT" in warn_codes
    assert "MISSING_REFERENCED_FILE" in warn_codes
    assert "MISSING_EXTERNAL_DOC" in warn_codes

    assert len(arch["diagrams"]) == 13
    assert len(arch["assumptions"]) >= 2
    assert len(arch["open_questions"]) >= 2

    # Source excerpt accuracy
    excerpt = source_excerpt(
        {"documentation": doc_text, "views": views_text}, "documentation", 1, 1
    )
    assert excerpt == "Analysis Plan:"


def test_tiny_fixture_preprocessing(tiny_fixture_paths: tuple[Path, Path]) -> None:
    doc_path, views_path = tiny_fixture_paths
    arch = preprocess(
        doc_path.read_text(encoding="utf-8"),
        views_path.read_text(encoding="utf-8"),
        doc_filename=doc_path.name,
        views_filename=views_path.name,
    )
    validate_architecture(arch)
    assert {r["id"] for r in arch["requirements"]} == {"FR-1", "ASR-1"}
    assert len(arch["diagrams"]) == 2
    assert arch["diagrams"][0]["name"] == "InventoryUseCase"


def test_preprocess_error_cases() -> None:
    with pytest.raises(InputError) as exc1:
        preprocess("", "@startuml X\nA->B\n@enduml")
    assert exc1.value.code == "INPUT_INVALID"

    with pytest.raises(InputError) as exc2:
        preprocess("# Architecture\nSome prose.", "# Views\nNo diagrams here.")
    assert exc2.value.code == "UML_MISSING"


def test_preprocess_unknown_fence_and_unclosed_fence() -> None:
    doc = "# System\nFR-1: Do something.\n```customlang\nfoo bar\n```\n```unclosed\nx\n"
    views = "## ScenarioView\n```plantuml\n@startuml D1\nactor A\n@enduml\n```"
    arch = preprocess(doc, views)
    assert any(a["kind"] == "other" and a["language"] == "customlang" for a in arch["artifacts"])
    assert any(w["code"] == "MALFORMED_FENCE" for w in arch["warnings"])


def test_tiny_fixture_extracts_non_component_suffixed_components(
    tiny_fixture_paths: tuple[Path, Path],
) -> None:
    doc_path, views_path = tiny_fixture_paths
    arch = preprocess(
        doc_path.read_text(encoding="utf-8"),
        views_path.read_text(encoding="utf-8"),
        doc_filename=doc_path.name,
        views_filename=views_path.name,
    )
    comp_names = [c["name"] for c in arch["components"]]
    assert comp_names == ["InventoryService", "CatalogStore"]
    assert "Components" not in comp_names
