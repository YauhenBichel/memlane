"""The `memlane` command."""

from __future__ import annotations

import argparse
import sys

from . import __version__


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="memlane", description="One local fact store for your LLM sessions."
    )
    parser.add_argument("--version", action="version", version=f"memlane {__version__}")
    parser.parse_args(argv)
    parser.print_help()
    return 0


if __name__ == "__main__":
    sys.exit(main())
