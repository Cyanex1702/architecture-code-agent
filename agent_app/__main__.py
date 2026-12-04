"""Module entrypoint dispatching CLI when arguments are provided or GUI otherwise."""

from __future__ import annotations

import sys


def main() -> int:
    if len(sys.argv) > 1:
        from .cli import main as cli_main

        return cli_main(sys.argv[1:])
    from .gui import launch

    return launch()


if __name__ == "__main__":
    raise SystemExit(main())
