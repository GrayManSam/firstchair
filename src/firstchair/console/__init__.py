"""``fchair``: the Firstchair console, a live terminal dashboard.

Run ``fchair`` (or ``firstchair`` with no command) in a project to watch
it, or in a folder of projects to watch every one with Firstchair state.
The console needs the optional ``tui`` extra: ``pip install 'firstchair[tui]'``.
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

INSTALL_HINT = (
    "The Firstchair console needs Textual. Install it with\n"
    "  uv tool install --prerelease allow 'firstchair[tui]'\n"
    "or  pip install 'firstchair[tui]'"
)
VIEWS = ("scores", "workers", "accounts", "runs", "switch")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="fchair",
        description="Live console for Firstchair scores, delegate workers and accounts.",
    )
    parser.add_argument(
        "--repo", action="append", type=Path, default=[], metavar="PATH",
        help="Also watch this checkout. Repeatable",
    )
    parser.add_argument(
        "--no-mouse", action="store_true",
        help="Leave the mouse to the terminal, so clicks reach tmux or another multiplexer "
             "(also: FIRSTCHAIR_CONSOLE_MOUSE=0)",
    )
    parser.add_argument("view", nargs="?", choices=VIEWS, help="Open straight to one view")
    args = parser.parse_args(argv)
    try:
        from .app import FirstchairConsole
    except ImportError:
        print(INSTALL_HINT, file=sys.stderr)
        return 2
    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        print("fchair needs an interactive terminal. Use firstchair conduct status or "
              "firstchair delegate list for plain output.", file=sys.stderr)
        return 2
    mouse = not args.no_mouse and os.environ.get("FIRSTCHAIR_CONSOLE_MOUSE") != "0"
    FirstchairConsole(Path.cwd(), tuple(args.repo), open_view=args.view).run(mouse=mouse)
    return 0
