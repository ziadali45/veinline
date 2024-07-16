"""Shared CLI plumbing: output emission and the module contract.

Each command area is a module with ``COMMAND``, ``NEEDS_DB``,
``register(subparsers)``, and ``run(args, store, out)``. The package
``__init__`` owns the top-level parser and dispatch; area modules own
their flags and formatting and call domain/store APIs only. Paging
flags and list emission also live here so every area spells them the
same way.
"""

from __future__ import annotations

import argparse
import json
from datetime import date, datetime
from typing import TYPE_CHECKING, Protocol, TextIO

import structlog

from veinline.errors import StorageError

if TYPE_CHECKING:
    from veinline.store import Store

log: structlog.stdlib.BoundLogger = structlog.get_logger("veinline")


class CliModule(Protocol):
    """Contract every command-area module satisfies."""

    COMMAND: str
    NEEDS_DB: bool

    def register(self, sub: argparse._SubParsersAction[argparse.ArgumentParser]) -> None: ...

    def run(self, args: argparse.Namespace, store: Store | None, out: TextIO) -> int: ...


def emit(args: argparse.Namespace, payload: dict[str, object], text: str, out: TextIO) -> None:
    """Write one result as JSON (``--json``) or human text."""
    if args.json:
        out.write(json.dumps(payload, indent=2, sort_keys=True) + "\n")
    else:
        out.write(text + "\n")


def require_store(store: Store | None) -> Store:
    """Narrow the optional store for commands that declared NEEDS_DB."""
    if store is None:
        raise StorageError("command requires a database but none was opened")
    return store


def iso_or_none(value: date | datetime | None) -> str | None:
    return value.isoformat() if value is not None else None


DATETIME_HELP = "ISO datetime, YYYY-MM-DDTHH:MM; naive values are read as UTC"


def add_page_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--limit", type=int, default=100)
    parser.add_argument("--offset", type=int, default=0)


def emit_listing(
    args: argparse.Namespace,
    key: str,
    entries: list[dict[str, object]],
    lines: list[str],
    empty_text: str,
    *,
    out: TextIO,
) -> None:
    emit(args, {key: entries, "count": len(entries)}, "\n".join(lines) or empty_text, out)
