"""Run one offline preview day, or read the agenda without advancing it."""

import argparse
import json
import sqlite3
import sys
from pathlib import Path

from kit.store import read

from .agenda import decide
from .briefing import render
from .memory import append, latest


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--state", required=True, type=Path, help="Dedicated preview directory")
    parser.add_argument("--json", action="store_true", help="Print the complete receipt")
    commands = parser.add_subparsers(dest="command", required=True)
    advance = commands.add_parser("advance", help="Record one synthetic day")
    advance.add_argument("input", help="Day JSON file, or - for stdin")
    show = commands.add_parser("show", help="Resume without changing the agenda")
    show.add_argument("project", nargs="?", help="Show just this project")
    args = parser.parse_args(argv)
    try:
        if args.command == "advance":
            day = json.load(sys.stdin) if args.input == "-" else read(args.input)
            args.state.mkdir(parents=True, exist_ok=True)
            receipt = append(args.state, day, decide)
            text = receipt["message"]
        else:
            receipt = latest(args.state)
            if not receipt:
                raise ValueError("No saved preview days here.")
            projects = receipt["projects"]
            if args.project:
                if args.project not in projects:
                    raise ValueError("Unknown project.")
                receipt = projects[args.project]
                text = render("recall", args.project, receipt)
            else:
                lines = [f"{receipt['date']} | Focus: {receipt['focus'] or 'none'}"]
                lines.extend(render("recall", key, value) for key, value in projects.items())
                text = "\n".join(lines)
        if args.json:
            print(json.dumps(receipt, allow_nan=False, sort_keys=True))
        elif text:
            print(text)
    except (TypeError, ValueError, OSError, sqlite3.Error) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
