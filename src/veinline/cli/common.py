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
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from typing import TYPE_CHECKING, TextIO, TypeAlias, TypeVar

import structlog

from veinline.records import render_values
from veinline.timeutil import parse_datetime, utc_now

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


def add_at_argument(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--at", default=None, help=DATETIME_HELP)


def add_notes_argument(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--notes", default="")


def moment_or_now(text: str | None, field: str) -> datetime:
    """Parse an optional datetime flag, defaulting to now."""
    return parse_datetime(text, field) if text else utc_now()


def at_moment(args: argparse.Namespace) -> datetime:
    """The ``--at`` moment of a mutating command, defaulting to now."""
    return moment_or_now(args.at, "at")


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


RecordT = TypeVar("RecordT")


def emit_record(
    args: argparse.Namespace, key: str, record: object, text: str, out: TextIO
) -> None:
    """Emit one record under ``key`` with its human-readable line."""
    emit(args, {key: render_values(record)}, text, out)


def emit_records(
    args: argparse.Namespace,
    key: str,
    records: Sequence[RecordT],
    line: Callable[[RecordT], str],
    empty_text: str,
    *,
    out: TextIO,
) -> None:
    """Emit a listing of records, one rendered entry and line each."""
    entries = [render_values(record) for record in records]
    emit_listing(args, key, entries, [line(record) for record in records], empty_text, out=out)
