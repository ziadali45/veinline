"""Shared plumbing for the repository modules.

Every mutation in this area follows the same contract: a non-blank
actor for the audit trail, and one transaction covering the write and
its audit rows. The ``mutation`` decorator is that contract in one
place. ``fetch`` and ``require_new`` cover the two identifier lookups
every repository repeats; table and column names are internal
literals, values are always bound parameters.
"""

from __future__ import annotations

import json
import re
import sqlite3
import types
from collections.abc import Callable, Sequence
from dataclasses import fields, is_dataclass
from datetime import date, datetime
from enum import Enum
from functools import wraps
from typing import (
    Concatenate,
    ParamSpec,
    TypeVar,
    Union,
    cast,
    get_args,
    get_origin,
    get_type_hints,
)

from veinline.errors import NotFoundError, StorageError
from veinline.failures import block
from veinline.store import Store, require_actor
from veinline.timeutil import format_datetime, stored_datetime
from veinline.validation import validate_page

P = ParamSpec("P")
R = TypeVar("R")
RecordT = TypeVar("RecordT")


def mutation(
    function: Callable[Concatenate[Store, P], R],
) -> Callable[Concatenate[Store, P], R]:
    """Run a repository mutation in one audited transaction.

    The wrapped function takes ``actor`` as a keyword argument; it is
    validated (and stripped) before the transaction opens, and every
    write inside, audit rows included, commits or rolls back together.
    """

    @wraps(function)
    def wrapper(store: Store, *args: P.args, **kwargs: P.kwargs) -> R:
        raw_actor = kwargs.get("actor")
        if not isinstance(raw_actor, str):
            raise TypeError("mutation requires an actor keyword argument")
        kwargs["actor"] = require_actor(raw_actor)
        with store.transaction():
            return function(store, *args, **kwargs)

    return cast(Callable[Concatenate[Store, P], R], wrapper)


# Primary-key column per table this area looks up by identifier.
# This mapping is also the closed allowlist of tables the helpers
# below will interpolate into SQL; column and ordering identifiers
# must match the identifier pattern. Anything else is a programming
# error and fails typed instead of reaching the database.
_KEY_COLUMNS = {
    "collection_sessions": "session_id",
    "donations": "donation_id",
    "donor_assessments": "assessment_id",
    "donor_deferrals": "deferral_id",
    "donor_reactions": "reaction_id",
}

_IDENTIFIER = re.compile(r"[a-z][a-z0-9_]*")


def _table(name: str) -> str:
    if name not in _KEY_COLUMNS:
        raise StorageError(f"table {name!r} is not in the repository allowlist")
    return name


def _column(name: str) -> str:
    if not _IDENTIFIER.fullmatch(name):
        raise StorageError(f"column {name!r} is not a plain identifier")
    return name


def _order(clause: str) -> str:
    parts = [part.strip() for part in clause.split(",")]
    checked = []
    for part in parts:
        column, _, direction = part.partition(" ")
        if direction not in ("", "ASC", "DESC"):
            raise StorageError(f"ordering {clause!r} is not plain identifiers")
        checked.append(_column(column) + (f" {direction}" if direction else ""))
    return ", ".join(checked)


def fetch(store: Store, table: str, value: str, code: str) -> sqlite3.Row:
    key = _KEY_COLUMNS[_table(table)]
    row = store.query_one(f"SELECT * FROM {table} WHERE {key} = ?", (value,))
    if row is None:
        raise NotFoundError(f"{key} {value} not found", code=code)
    return row


def require_new(store: Store, table: str, value: str, code: str) -> None:
    """Refuse a duplicate identifier before inserting it."""
    key = _KEY_COLUMNS[_table(table)]
    if store.exists(f"SELECT 1 FROM {table} WHERE {key} = ?", (value,)):
        block(f"{key} {value} already exists", code)


def insert(store: Store, table: str, values: dict[str, object]) -> None:
    """Insert one row; column names are internal literals, values bound."""
    columns = ", ".join(_column(column) for column in values)
    placeholders = ", ".join("?" for _ in values)
    store.execute(
        f"INSERT INTO {_table(table)} ({columns}) VALUES ({placeholders})",
        tuple(values.values()),
    )


def update(store: Store, table: str, value: str, changes: dict[str, object]) -> None:
    """Update one row by primary key; see ``insert`` for the contract."""
    assignments = ", ".join(f"{_column(column)} = ?" for column in changes)
    key = _KEY_COLUMNS[_table(table)]
    store.execute(
        f"UPDATE {_table(table)} SET {assignments} WHERE {key} = ?", (*changes.values(), value)
    )


def page(
    store: Store,
    table: str,
    filters: Sequence[tuple[str, object]],
    order: str,
    page_range: tuple[int, int],
) -> list[sqlite3.Row]:
    """Paged select with literal filter conditions and bound values."""
    where = f" WHERE {' AND '.join(condition for condition, _ in filters)}" if filters else ""
    params = (*(value for _, value in filters), *validate_page(*page_range))
    sql = f"SELECT * FROM {_table(table)}{where} ORDER BY {_order(order)} LIMIT ? OFFSET ?"
    return store.query(sql, params)


def chosen(candidates: list[tuple[str, object]]) -> list[tuple[str, object]]:
    """Drop optional filters the caller did not supply."""
    return [(condition, value) for condition, value in candidates if value is not None]


def audit(store: Store, actor: str, action: str, entity_id: str, detail: str) -> None:
    """Audit one mutation; the entity type is the action's prefix.

    Actions in this area are named ``<entity>.<verb>`` (for example
    ``donation.collect``), so the entity type never needs repeating.
    """
    store.audit(actor, action, action.split(".", 1)[0], entity_id, detail)


def sum_by(rows: Sequence[sqlite3.Row], key: str, value: str = "n") -> dict[str, int]:
    """Total a grouped-count column by another column's value."""
    totals: dict[str, int] = {}
    for row in rows:
        totals[str(row[key])] = totals.get(str(row[key]), 0) + int(row[value])
    return totals


def render_values(record: object, *, storage: bool = False, **extra: object) -> dict[str, object]:
    """Render a dataclass record as JSON payload or storage row values.

    Enums, dates and datetimes become their text forms either way;
    storage additionally encodes booleans as integers and tuples as
    JSON text, matching the schema. ``extra`` adds derived fields.
    """
    values = {key: _render(value, storage) for key, value in vars(record).items()}
    values.update(extra)
    return values


def _render(value: object, storage: bool) -> object:
    if isinstance(value, Enum):
        return value.value
    if isinstance(value, datetime):
        return format_datetime(value)
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, bool):
        return int(value) if storage else value
    if isinstance(value, tuple):
        return json.dumps(list(value)) if storage else list(value)
    return value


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
    str: str,
    bool: bool,
    int: lambda raw: int(cast(int, raw)),
    float: lambda raw: float(cast(float, raw)),
    date: lambda raw: date.fromisoformat(str(raw)),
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
