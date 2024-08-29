"""Shared plumbing for the repository modules.

Every mutation in this area follows the same contract: a non-blank
actor for the audit trail, and one transaction covering the write and
its audit rows. The ``mutation`` decorator is that contract in one
place. ``fetch`` and ``require_new`` cover the two identifier lookups
every repository repeats; table and column names are internal
literals, values are always bound parameters.
"""

from __future__ import annotations

import re
import sqlite3
from collections.abc import Callable, Sequence
from functools import wraps
from typing import (
    Concatenate,
    ParamSpec,
    TypeVar,
    cast,
)

from veinline.errors import NotFoundError, StorageError
from veinline.failures import block
from veinline.records import from_row, render_values
from veinline.store import Store, require_actor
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
    "component_units": "unit_id",
    "donations": "donation_id",
    "donor_assessments": "assessment_id",
    "donor_deferrals": "deferral_id",
    "donor_reactions": "reaction_id",
    "storage_locations": "location_id",
    "hospitals": "hospital_id",
    "hospital_orders": "order_id",
    "order_lines": "line_id",
    "allocations": "allocation_id",
    "crossmatches": "crossmatch_id",
    "issues": "issue_id",
    "shipments": "shipment_id",
    "custody_events": "event_id",
    "unit_returns": "return_id",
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
    *,
    columns: str = "*",
) -> list[sqlite3.Row]:
    """Paged select with literal filter conditions and bound values.

    A filter value may be a tuple for ``IN (?, ...)`` conditions;
    its items are bound in order. ``columns`` is an internal literal
    column list, validated identifier by identifier.
    """
    where = f" WHERE {' AND '.join(condition for condition, _ in filters)}" if filters else ""
    bound: list[object] = []
    for _, value in filters:
        bound.extend(value if isinstance(value, tuple) else (value,))
    params = (*bound, *validate_page(*page_range))
    checked = "*" if columns == "*" else ", ".join(_column(c.strip()) for c in columns.split(","))
    sql = f"SELECT {checked} FROM {_table(table)}{where} ORDER BY {_order(order)} LIMIT ? OFFSET ?"
    return store.query(sql, params)


def get_record(
    store: Store, table: str, value: str, code: str, record_type: type[RecordT]
) -> RecordT:
    """Fetch one row by identifier and build its record in one step."""
    return from_row(record_type, fetch(store, table, value, code))


def insert_record(store: Store, table: str, record: object, **extra: object) -> None:
    """Insert a dataclass record; ``extra`` carries derived columns."""
    insert(store, table, render_values(record, storage=True, **extra))


def page_records(
    store: Store,
    table: str,
    filters: Sequence[tuple[str, object]],
    order: str,
    page_range: tuple[int, int],
    *,
    record_type: type[RecordT],
) -> tuple[RecordT, ...]:
    """Paged select built straight into records; see ``page``."""
    rows = page(store, table, filters, order, page_range)
    return tuple(from_row(record_type, row) for row in rows)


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
