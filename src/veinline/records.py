"""Dataclass records to and from stored rows and JSON payloads.

One home for the conversion every repository repeats: a record's
fields match its table's columns by design, so ``render_values``
writes it and ``from_row`` reads it back, with field types deciding
the parsing. Neither direction is re-implemented per area. The
keyword-only field mixins below are the trailing fields records
share across areas, spelled once so they cannot drift.
"""

from __future__ import annotations

import json
import sqlite3
import types
from collections.abc import Callable
from dataclasses import dataclass, fields, is_dataclass
from datetime import date, datetime
from decimal import Decimal
from enum import Enum
from fractions import Fraction
from typing import TypeVar, Union, cast, get_args, get_origin, get_type_hints

from veinline.errors import StorageError
from veinline.timeutil import format_datetime, stored_datetime

RecordT = TypeVar("RecordT")


@dataclass(frozen=True, kw_only=True)
class Noted:
    """Free-text operator notes; keyword-only, so always trailing."""

    notes: str = ""


@dataclass(frozen=True, kw_only=True)
class Acted(Noted):
    """Operator who recorded the record, beside its notes.

    Records stamped with the acting operator at write time share
    this trailing pair instead of redeclaring ``actor`` per area.
    """

    actor: str = ""


@dataclass(frozen=True, kw_only=True)
class Reasoned:
    """Stable reason codes explaining an assessment or refusal."""

    reason_codes: tuple[str, ...]

    @property
    def fits(self) -> bool:
        """True when no reason code stands against the verdict."""
        return not self.reason_codes


@dataclass(frozen=True, kw_only=True)
class RecordedBy:
    """Operator who recorded the record, for attribution."""

    recorded_by: str


def render_values(record: object, *, storage: bool = False, **extra: object) -> dict[str, object]:
    """Render a dataclass record as JSON payload or storage row values.

    Enums, dates and datetimes become their text forms either way;
    storage additionally encodes booleans as integers and tuples as
    JSON text, matching the schema, and flattens a nested dataclass
    field into its own columns (the inverse of ``from_row``).
    ``extra`` adds derived fields.
    """
    values: dict[str, object] = {}
    for key, value in vars(record).items():
        if storage and is_dataclass(value) and not isinstance(value, type):
            values.update(render_values(value, storage=True))
        else:
            values[key] = _render(value, storage)
    values.update(extra)
    return values


def _render(value: object, storage: bool) -> object:
    rendered: object = value
    if isinstance(value, Enum):
        rendered = value.value
    elif isinstance(value, datetime):
        rendered = format_datetime(value)
    elif isinstance(value, date):
        rendered = value.isoformat()
    elif isinstance(value, bool):
        rendered = int(value) if storage else value
    elif isinstance(value, (Decimal, Fraction)):
        # Exact numbers travel as text in both directions: a float
        # rendering would round the very value the type exists to keep.
        rendered = str(value)
    elif isinstance(value, tuple):
        rendered_items = [_render(item, storage) for item in value]
        rendered = json.dumps(list(value)) if storage else rendered_items
    elif is_dataclass(value) and not isinstance(value, type):
        rendered = render_values(value, storage=storage)
    return rendered


def from_rows(record_type: type[RecordT], rows: list[sqlite3.Row]) -> tuple[RecordT, ...]:
    """Build records from stored rows; the plural of ``from_row``."""
    return tuple(from_row(record_type, row) for row in rows)


def from_row(record_type: type[RecordT], row: sqlite3.Row, **overrides: object) -> RecordT:
    """Build a dataclass record from a stored row, field by field.

    Column names match field names (the schema is designed that
    way); the field's type decides parsing: enums via their
    ``parse``, datetimes via ``stored_datetime``, JSON text back to
    tuples, integers to booleans. ``overrides`` supplies derived
    fields with no column of their own. This is the exact inverse
    of ``render_values(..., storage=True)``.
    """
    hints = get_type_hints(record_type)
    values: dict[str, object] = {}
    for field in fields(record_type):  # type: ignore[arg-type]
        if field.name in overrides:
            values[field.name] = overrides[field.name]
        elif is_dataclass(hints[field.name]):
            values[field.name] = from_row(hints[field.name], row)
        else:
            values[field.name] = _parse_stored(hints[field.name], row[field.name])
    return record_type(**values)


_SCALAR_PARSERS: dict[object, Callable[[object], object]] = {
    str: str, bool: bool, int: lambda raw: int(cast(int, raw)),
    float: lambda raw: float(cast(float, raw)), date: lambda raw: date.fromisoformat(str(raw)),
    Decimal: lambda raw: Decimal(str(raw)), Fraction: lambda raw: Fraction(str(raw)),
    datetime: lambda raw: stored_datetime(str(raw)),
}


def _parse_stored(hint: object, raw: object) -> object:
    if get_origin(hint) in (Union, types.UnionType):
        options = [option for option in get_args(hint) if option is not type(None)]
        return None if raw is None or raw == "" else _parse_stored(options[0], raw)
    if get_origin(hint) is tuple:
        return tuple(json.loads(str(raw)))
    if hint in _SCALAR_PARSERS:
        return _SCALAR_PARSERS[hint](raw)
    if isinstance(hint, type) and issubclass(hint, Enum):
        parse = getattr(hint, "parse", None)
        return parse(str(raw)) if parse is not None else hint(raw)
    raise StorageError(f"no stored-value parser for {hint!r}")
