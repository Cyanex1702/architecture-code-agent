"""Entrypoint for the standalone Space Fractions desktop application."""

from __future__ import annotations

import argparse
from pathlib import Path

from space_fractions.desktop_gui import launch_desktop


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Launch the standalone Space Fractions desktop GUI application."
    )
    parser.add_argument(
        "--db",
        type=Path,
        default=None,
        help="Optional path to SQLite database file (default: ./data/space_fractions.db).",
    )
    args = parser.parse_args(argv)
    return launch_desktop(args.db)


if __name__ == "__main__":
    raise SystemExit(main())
