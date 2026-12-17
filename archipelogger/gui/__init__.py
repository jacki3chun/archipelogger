"""Desktop window for archipelogger."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path


def main(argv: list[str] | None = None) -> int:
    from ..paths import default_config_path

    parser = argparse.ArgumentParser(prog="archipelogger-gui")
    parser.add_argument("--config", type=Path, default=default_config_path())
    parser.add_argument("--connect", action="store_true", help="connect as soon as the window opens")
    args = parser.parse_args(argv)
    from .app import run

    return run(args.config, connect=args.connect)


if __name__ == "__main__":
    sys.exit(main())
