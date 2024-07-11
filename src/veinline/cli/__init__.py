"""Thin command-line layer: parse, call, format.

Business rules live in the domain modules and persistence in the
repositories; command-area modules under this package only translate
arguments into calls and results into text or JSON, applying the
exit-code contract from ``veinline.errors``. This module owns the
top-level parser, the area registry, and dispatch.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import TextIO

from veinline import __version__
from veinline.cli import (
    compat_cli,
    donation_cli,
    donor_cli,
    inventory_cli,
    reaction_cli,
    session_cli,
    testing_cli,
)
from veinline.cli.common import CliModule, emit
from veinline.errors import VeinlineError
from veinline.store import Store

# Command areas register here; adding an area is one module plus one
# entry in this tuple, never surgery on the dispatcher.
MODULES: tuple[CliModule, ...] = (
    donor_cli,
    compat_cli,
    session_cli,
    donation_cli,
    reaction_cli,
    inventory_cli,
    testing_cli,
)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="veinline",
        description="Operations CLI for a blood transfusion service.",
    )
    parser.add_argument("--version", action="version", version=f"veinline {__version__}")
    parser.add_argument("--db", default="veinline.db", help="database file (default: %(default)s)")
    parser.add_argument("--json", action="store_true", help="emit JSON instead of text")
    parser.add_argument(
        "--actor",
        default="",
        help="who is performing a mutation; required for writes and audited",
    )
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("init", help="create or migrate the database")
    for module in MODULES:
        module.register(sub)
    return parser


def _run_init(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    emit(
        args,
        {"db": args.db, "schema_version": store.schema_version},
        text=f"database ready at {args.db} (schema {store.schema_version})",
        out=out,
    )
    return 0


def main(argv: Sequence[str] | None = None, *, out: TextIO | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    stream = out if out is not None else sys.stdout
    try:
        if args.command == "init":
            with Store(Path(args.db)) as store:
                return _run_init(args, store, stream)
        module = next(item for item in MODULES if args.command == item.COMMAND)
        if not module.NEEDS_DB:
            return module.run(args, None, stream)
        with Store(Path(args.db)) as store:
            return module.run(args, store, stream)
    except VeinlineError as exc:
        if args.json:
            stream.write(
                json.dumps({"error": exc.code, "message": exc.message}, sort_keys=True) + "\n"
            )
        else:
            sys.stderr.write(f"error [{exc.code}]: {exc.message}\n")
        return exc.exit_status


if __name__ == "__main__":
    raise SystemExit(main())
