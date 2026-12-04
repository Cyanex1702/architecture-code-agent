"""Manual paid live DeepSeek smoke test (requires DEEPSEEK_API_KEY in environment)."""

from __future__ import annotations

import argparse
import os
import sys
import threading
from pathlib import Path

from agent_app.config import load_settings
from agent_app.engine import AgentEngine
from agent_app.llm import DeepSeekClient, probe
from agent_app.models import ApprovalRequest, RunEvent, RunRequest


def main() -> int:
    parser = argparse.ArgumentParser(description="Manual live smoke run against DeepSeek API.")
    parser.add_argument(
        "--fixture",
        choices=["tiny", "space_fractions"],
        default="tiny",
        help="Fixture to run after initial probe.",
    )
    parser.add_argument(
        "--out",
        type=Path,
        default=Path("./runs_live"),
        help="Output parent directory.",
    )
    parser.add_argument(
        "--allow-execution",
        action="store_true",
        help="Allow interactive verification execution.",
    )
    args = parser.parse_args()

    key = os.environ.get("DEEPSEEK_API_KEY", "").strip()
    if not key:
        print("DEEPSEEK_API_KEY environment variable is not set.", file=sys.stderr)
        return 2

    settings = load_settings()
    cancel = threading.Event()
    print(f"Probing model={settings.model}...")
    probe_usage = probe(key, settings.model, cancel)
    print(f"Probe usage: in={probe_usage.input_tokens}, out={probe_usage.output_tokens}")

    repo_root = Path(__file__).resolve().parent.parent
    fixture_dir = repo_root / "examples" / args.fixture
    doc_path = fixture_dir / "Architecture_Documentation.md"
    views_path = fixture_dir / "Architecture_View.md"

    def emit(ev: RunEvent) -> None:
        print(f"[{ev.at}] [{ev.phase.value}] {ev.kind}: {ev.message}")

    def approve(req: ApprovalRequest) -> bool:
        if not args.allow_execution:
            return False
        print(f"Approve {req.recipe} ({req.argv})? [y/N]: ", end="", flush=True)
        return input().strip().lower() in {"y", "yes"}

    engine = AgentEngine(DeepSeekClient, emit, approve)
    res = engine.run(
        RunRequest(
            doc=doc_path,
            views=views_path,
            output_parent=args.out,
            settings=settings,
            allow_execution=args.allow_execution,
        ),
        key,
        cancel,
    )
    print(f"Terminal status={res.status.value}, root={res.root}, cost=${res.estimated_cost_usd}")
    return 0 if res.status.value == "SUCCESS" else 3


if __name__ == "__main__":
    raise SystemExit(main())
