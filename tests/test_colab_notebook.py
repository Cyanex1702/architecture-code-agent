"""Offline schema, syntax, and hygiene checks for the Google Colab notebook."""

from __future__ import annotations

import json
from pathlib import Path


def test_colab_notebook_structure_and_diagnostics() -> None:
    nb_path = Path(__file__).resolve().parent.parent / "notebooks" / "colab_t4_test.ipynb"
    assert nb_path.is_file()
    data = json.loads(nb_path.read_text(encoding="utf-8"))
    assert data["nbformat"] == 4
    cells = data["cells"]
    assert len(cells) >= 8

    all_code: list[str] = []
    for idx, cell in enumerate(cells):
        if cell["cell_type"] == "code":
            assert cell["outputs"] == []
            assert cell["execution_count"] is None
            src = "".join(cell["source"])
            compile(src, f"colab_t4_test.ipynb:cell_{idx}", "exec")
            all_code.append(src)

    combined = "\n".join(all_code)
    assert "ollama ps" in combined
    assert "--version" in combined
    assert "colab_env.json" in combined
    assert "LOOP_CAP_SCALE" in combined
    assert "colab_agent_output.txt" in combined
    assert ("capture_output" in combined) or ("PIPE" in combined)


def test_ollama_show_capabilities_parser_handles_indented_sections() -> None:
    import ast

    nb_path = Path(__file__).resolve().parent.parent / "notebooks" / "colab_t4_test.ipynb"
    data = json.loads(nb_path.read_text(encoding="utf-8"))
    code_cells = ["".join(c["source"]) for c in data["cells"] if c["cell_type"] == "code"]
    cell4 = next(src for src in code_cells if "_ollama_show_has_tools" in src)

    tree = ast.parse(cell4)
    fn_node = next(
        n
        for n in tree.body
        if isinstance(n, ast.FunctionDef) and n.name == "_ollama_show_has_tools"
    )
    ns: dict = {}
    exec(compile(ast.Module(body=[fn_node], type_ignores=[]), "<cell4>", "exec"), ns)
    has_tools = ns["_ollama_show_has_tools"]

    with_tools = (
        "  Model\n"
        "    architecture    qwen3\n"
        "  Capabilities\n"
        "    completion\n"
        "    tools\n"
        "    thinking\n"
        "  Parameters\n"
        "    temperature    0.6\n"
    )
    assert has_tools(with_tools) is True

    without_tools = (
        "  Model\n"
        "    architecture    llama\n"
        "  Capabilities\n"
        "    completion\n"
        "  Template\n"
        "    {{ if .Tools }}tools{{ end }}\n"
    )
    assert has_tools(without_tools) is False
