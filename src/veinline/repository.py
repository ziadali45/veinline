"""Shared plumbing for the repository modules.

Allowlisted SQL helpers live in veinline.repository_sql and are
re-exported here; Repository is the mutation/audit contract."""

from __future__ import annotations

import sqlite3
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import datetime
from enum import Enum

from veinline.failures import block
from veinline.records import RecordT, from_rows
from veinline.repository_sql import (
    SnapshotT,
    _column,
    _key_column,
    _order,
    _table,
    audit,
    chosen,
    fetch,
    get_record,
    insert,
    insert_record,
    page,
    page_records,
    require_new,
    sum_by,
    update,
    update_guarded,
)
from veinline.store import Store, require_actor
from veinline.timeutil import require_aware
from veinline.validation import validate_page

__all__ = [
    "Repository",
    "audit",
    "chosen",
    "fetch",
    "get_record",
    "insert",
    "insert_record",
    "page",
    "page_records",
    "require_new",
    "sum_by",
    "update",
    "update_guarded",
]


class Repository:
    """Base for area repositories sharing one :class:`Store`.

    Repositories own SQL for their tables and compose each other over
    the same connection, so a multi-area write still happens inside
    one transaction boundary opened on the shared store. The short
    helpers below are the one spelling of the calls every area makes;
    area code should not reach through ``self._store`` for them.
    """

    def __init__(self, store: Store) -> None:
        self._store = store

    @contextmanager
    def _write(self, actor: str, at: datetime | None = None) -> Iterator[str]:
        """One audited mutation: cleaned actor, aware instant, one transaction.

        Yields the cleaned actor for audit rows; every write inside,
        audit included, commits or rolls back together. Nested calls
        join the outer transaction.
        """
        cleaned = require_actor(actor)
        if at is not None:
            require_aware(at)
        with self._store.transaction():
            yield cleaned

    def _audit(
        self, actor: str, action: str, entity_type: str, entity_id: str, detail: str
    ) -> None:
        self._store.audit(actor, action, entity_type, entity_id, detail)

    def _audit_event(self, actor: str, action: str, entity_id: str, detail: str) -> None:
        """Audit with the entity type derived from the action; see ``audit``."""
        audit(self._store, actor, action, entity_id, detail)

    def _record_snapshot(self, checked: SnapshotT, *, actor: str, correction_reason: str,
                         noun: str, load: Callable[[str], SnapshotT | None],
                         corrections: Callable[[SnapshotT, SnapshotT], list[str]],
                         write: Callable[[SnapshotT], None],
                         summary: Callable[[SnapshotT], str]) -> SnapshotT:
        """Record one donor snapshot whole, with the correction contract.

        The area supplies how its snapshot loads, what counts as
        correcting it, how it is written, and how the audit row
        summarises it; donor existence, the correction-reason guard,
        the transaction, and the ``<noun>.recorded``/``.corrected``
        audit action are the shared contract around those.
        """
        with self._write(actor, at=checked.tested_at) as recorder:
            self._store.get_donor(checked.donor_id)
            existing = load(checked.donor_id)
            changes = corrections(existing, checked) if existing is not None else []
            suffix = self._correction_suffix(changes, correction_reason,
                                             checked.donor_id, noun)
            write(checked)
            action = f"{noun}.corrected" if changes else f"{noun}.recorded"
            self._audit_event(recorder, action, checked.donor_id, summary(checked) + suffix)
        return checked

    def _correction_suffix(self, changes: list[str], correction_reason: str,
                           donor_id: str, noun: str) -> str:
        """Guard a snapshot correction; return its audit-detail suffix.

        Snapshot stores (phenotype, genotype) replace a donor's panel
        whole: extending it is ordinary recording, but contradicting
        or dropping an established result needs a stated reason. The
        guard runs before any write; the suffix explains the change
        in the audit row written with it.
        """
        reason = correction_reason.strip()
        if changes and not reason:
            block(f"correcting {donor_id} {noun} ({'; '.join(changes)})"
                  " requires a correction reason", "correction_reason_required")
        return f"; corrected {'; '.join(changes)}; reason: {reason}" if changes else ""

    def _execute(self, sql: str, params: tuple[object, ...] = ()) -> int:
        return self._store.execute(sql, params)

    def _query(self, sql: str, params: tuple[object, ...] = ()) -> list[sqlite3.Row]:
        return self._store.query(sql, params)

    def _query_records(self, record_type: type[RecordT], sql: str,
                       params: tuple[object, ...] = ()) -> tuple[RecordT, ...]:
        """Query rows built straight into records; see ``from_rows``."""
        return from_rows(record_type, self._query(sql, params))

    def _query_one(self, sql: str, params: tuple[object, ...] = ()) -> sqlite3.Row | None:
        return self._store.query_one(sql, params)

    def _exists(self, sql: str, params: tuple[object, ...] = ()) -> bool:
        return self._store.exists(sql, params)

    def _count(self, sql: str, params: tuple[object, ...] = ()) -> int:
        counted = self._store.scalar(sql, params)
        return int(counted) if isinstance(counted, int) else 0

    def _insert(self, table: str, record: object, **extra: object) -> None:
        insert_record(self._store, table, record, **extra)

    def _get(self, table: str, value: str, code: str, record_type: type[RecordT]) -> RecordT:
        return get_record(self._store, table, value, code, record_type)

    def _require_new(self, table: str, value: str, code: str) -> None:
        require_new(self._store, table, value, code)

    def _insert_new(self, table: str, record: object, *, key: str, code: str,
                    recorder: str, action: str, detail: str,
                    entity: str | None = None) -> None:
        """Insert one new record and audit it, refusing a duplicate key.

        The record-new sequence every area spells alike; callers run
        their own guards first and this inside ``_write``, so the row
        and its audit commit or roll back together.
        """
        self._require_new(table, key, code)
        self._insert(table, record)
        self._audit_event(recorder, action, entity or key, detail)

    def _rows_for(self, record_type: type[RecordT], table: str, column: str,
                  value: str, order: str | None = None) -> tuple[RecordT, ...]:
        """Every row of one table belonging to one owner, in order.

        Table and column are internal literals validated against the
        allowlists; the owner value is bound, never interpolated.
        """
        sql = f"SELECT * FROM {_table(table)} WHERE {_column(column)} = ?"
        if order is not None:
            sql += f" ORDER BY {_order(order)}"
        return self._query_records(record_type, sql, (value,))

    def _update(self, table: str, value: str, changes: dict[str, object]) -> None:
        update(self._store, table, value, changes)

    def _update_guarded(
        self, table: str, value: str, changes: dict[str, object], guard: tuple[str, object]
    ) -> int:
        """Guarded row update; see ``update_guarded`` for the contract."""
        return update_guarded(self._store, table, value, changes, guard)

    def _snapshot_donor_rows(self, table: str) -> list[sqlite3.Row]:
        """Donor rows joined to a per-donor snapshot table, in donor order.

        Phenotype and genotype snapshots are keyed by donor; the join
        guarantees a snapshot row for every donor returned, with the
        group and deferral columns list views need beside it.
        """
        return self._query(
            "SELECT donors.donor_id, donors.blood_group, donors.permanently_deferred,"
            f" donors.deferred_until FROM donors JOIN {_table(table)}"
            f" ON {_table(table)}.donor_id = donors.donor_id"
            " ORDER BY donors.donor_id")

    @staticmethod
    def _page_of(items: list[RecordT], limit: int, offset: int,
                 sort_key: Callable[[RecordT], tuple[bool, str]] | None = None,
                 ) -> tuple[RecordT, ...]:
        """Validate paging, optionally sort, and return one page."""
        validate_page(limit, offset)
        if sort_key is not None:
            items.sort(key=sort_key)
        return tuple(items[offset:offset + limit])

    def _count_where(self, table: str, column: str, value: object) -> int:
        """Rows in an allowlisted table whose column equals a bound value."""
        return self._count(
            f"SELECT COUNT(*) FROM {_table(table)} WHERE {_column(column)} = ?", (value,)
        )

    def _next_sequence(self, table: str, column: str, value: object) -> int:
        """Next 1-based sequence for a derived identifier scoped by a column.

        Scoped tables are append-only and callers run inside the write
        transaction, so COUNT+1 cannot race; ``_next_derived_id``
        additionally skips identifiers a user supplied by hand.
        """
        return self._count_where(table, column, value) + 1

    def _next_derived_id(self, table: str, column: str, value: str, prefix: str) -> str:
        """Derived ``<prefix>-<value>-<seq>`` id, skipping taken identifiers."""
        sequence = self._next_sequence(table, column, value)
        key = _key_column(table)
        while self._exists(f"SELECT 1 FROM {_table(table)} WHERE {_column(key)} = ?",
                           (f"{prefix}-{value}-{sequence}",)):
            sequence += 1
        return f"{prefix}-{value}-{sequence}"

    def _page(
        self,
        table: str,
        filters: dict[str, object],
        order: str,
        record_type: type[RecordT],
        *,
        limit: int = 100,
        offset: int = 0,
    ) -> tuple[RecordT, ...]:
        """Paged records filtered by equality on the given columns.

        ``None`` filter values are dropped (the caller did not supply
        that filter); enum values are stored by their value. Column
        names are internal literals validated by ``page``. Paging is
        validated here, so list methods need not repeat the check.
        """
        validate_page(limit, offset)
        conditions = [
            (f"{_column(column)} = ?", value.value if isinstance(value, Enum) else value)
            for column, value in filters.items()
            if value is not None
        ]
        return page_records(
            self._store, table, conditions, order, (limit, offset), record_type=record_type
        )
