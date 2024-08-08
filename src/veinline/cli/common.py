"""Shared CLI plumbing: output emission and the module contract.

Each command area module exports one ``AREA`` value: a ``DbArea``
whose handler receives an open store, or a ``PureArea`` for questions
that need no database. The package
``__init__`` owns the top-level parser and dispatch; area modules own
their flags and formatting and call domain/store APIs only. Paging
flags and list emission also live here so every area spells them the
same way.
"""

from __future__ import annotations

import argparse
import json
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime
from typing import TYPE_CHECKING, TextIO, TypeAlias

import structlog

if TYPE_CHECKING:
    from veinline.store import Store

log: structlog.stdlib.BoundLogger = structlog.get_logger("veinline")


# _SubParsersAction is subscriptable only in typeshed, so the
# alias is a string at runtime and a real type for mypy.
SubParsers: TypeAlias = "argparse._SubParsersAction[argparse.ArgumentParser]"
Register: TypeAlias = "Callable[[SubParsers], None]"


@dataclass(frozen=True)
class DbArea:
    """A command area whose handler receives an open store."""

    name: str
    register: Register
    run: Callable[[argparse.Namespace, Store, TextIO], int]


@dataclass(frozen=True)
class PureArea:
    """A command area answered from domain rules alone, no database."""

    name: str
    register: Register
    run: Callable[[argparse.Namespace, TextIO], int]


Area = DbArea | PureArea


def emit(args: argparse.Namespace, payload: dict[str, object], text: str, out: TextIO) -> None:
    """Write one result as JSON (``--json``) or human text."""
    if args.json:
        out.write(json.dumps(payload, indent=2, sort_keys=True) + "\n")
    else:
        out.write(text + "\n")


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
