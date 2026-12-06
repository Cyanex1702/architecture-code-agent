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
