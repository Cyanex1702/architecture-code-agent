"""Frozen Windows GUI entrypoint with packaging --self-test mode."""

from __future__ import annotations

import json
import os
import sys
import tempfile
import threading
import tkinter as tk
from pathlib import Path

from agent_app import __version__
from agent_app.config import delete_key, load_key, save_key
from agent_app.gui import launch
from agent_app.preprocess import preprocess
from agent_app.resources import load_prompt, load_schema
from agent_app.workspace import Workspace


def _run_self_test(report_path: Path) -> int:
    checks: dict[str, object] = {}
    ok = True
    try:
        # 1. Tk init & withdraw (allow headless skip only on non-Windows CI runners)
        try:
            root = tk.Tk()
            root.withdraw()
            checks["tk_version"] = str(tk.TkVersion)
            root.destroy()
        except tk.TclError:
            if (
                sys.platform != "win32"
                and not os.environ.get("DISPLAY")
                and not os.environ.get("WAYLAND_DISPLAY")
            ):
                checks["tk_version"] = "skipped_headless"
            else:
                raise

        # 2. Prompts & Draft 2020-12 schemas
        for name in ("plan", "generate", "verify"):
            txt = load_prompt(name)
            assert len(txt) > 50
        load_schema("architecture")
        load_schema("tools")
        checks["resources"] = "ok"

        # 3. Temp workspace + DPAPI roundtrip with dummy value (never touches real config)
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            ws = Workspace.create(tmp_dir)
            sha = ws.atomic_write("hello.txt", "world\n", create_only=True)
            assert len(sha) == 64

            dummy_key = "sk-selftest-dummy-0000"
            if sys.platform == "win32":
                save_key(dummy_key, base_dir=tmp_dir)
                loaded = load_key(base_dir=tmp_dir)
                assert loaded == dummy_key
                delete_key(base_dir=tmp_dir)
                checks["dpapi"] = "ok"
            else:
                checks["dpapi"] = "skipped_non_windows"

            # 4. Offline preprocess check
            arch = preprocess(
                "# SelfTest\nFR-1: Echo hello.\n",
                "## ScenarioView\n@startuml D1\nactor User\n@enduml\n",
            )
            assert len(arch["diagrams"]) == 1
            checks["preprocess"] = "ok"
            _ = threading.Event()
    except Exception as exc:
        ok = False
        checks["error"] = f"{type(exc).__name__}: {exc}"

    report_path.parent.mkdir(parents=True, exist_ok=True)
    report_path.write_text(
        json.dumps({"ok": ok, "version": __version__, "checks": checks}, indent=2) + "\n",
        encoding="utf-8",
    )
    return 0 if ok else 1


def main() -> int:
    if len(sys.argv) == 3 and sys.argv[1] == "--self-test":
        return _run_self_test(Path(sys.argv[2]))
    return launch()


if __name__ == "__main__":
    raise SystemExit(main())
