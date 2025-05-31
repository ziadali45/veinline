"""Read-only health and metrics queries over a database file.

Deliberately not built on ``Store``: opening a ``Store`` migrates,
switches the journal to WAL, and narrows permissions, and a health
check must observe the database as it is, never repair it into
looking healthy. This module opens the file read-only (``mode=ro``)
and only runs ``PRAGMA`` reads and ``COUNT`` queries, so it writes
no audit row and needs no actor; the CLI registers its verbs as
reads in ``roles.READ_VERBS`` like every other report.

A corrupt or missing file is a health answer, not an exception:
``check`` returns a failed report naming the problem. ``metrics``
cannot invent counts for an unusable database, so it raises
``StorageError`` (exit 2) instead.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path

from veinline.backup import CURRENT_SCHEMA_VERSION
from veinline.components import ComponentStatus
from veinline.errors import StorageError
from veinline.health import (
    HealthFacts,
    HealthReport,
    MetricsSnapshot,
    classify_health,
)
from veinline.orders import OrderStatus
from veinline.timeutil import stored_datetime, utc_now


@contextmanager
def _read_only(path: Path) -> Iterator[sqlite3.Connection]:
    uri = path.resolve().as_uri() + "?mode=ro"
    conn = sqlite3.connect(uri, uri=True)
    try:
        yield conn
    finally:
        conn.close()


def _scalar_int(conn: sqlite3.Connection, sql: str,
                params: tuple[object, ...] = ()) -> int:
    row = conn.execute(sql, params).fetchone()
    return int(row[0]) if row is not None and row[0] is not None else 0


def _pragma_text(conn: sqlite3.Connection, name: str) -> str:
    row = conn.execute(f"PRAGMA {name}").fetchone()
    return str(row[0]) if row is not None else ""


def _pragma_int(conn: sqlite3.Connection, name: str) -> int:
    row = conn.execute(f"PRAGMA {name}").fetchone()
    return int(row[0]) if row is not None else 0


def _table_counts(conn: sqlite3.Connection) -> dict[str, int]:
    tables = [str(row[0]) for row in conn.execute(
        "SELECT name FROM sqlite_master WHERE type = 'table'"
        " AND name NOT LIKE 'sqlite_%' ORDER BY name")]
    counts: dict[str, int] = {}
    for table in tables:
        quoted = '"' + table.replace('"', '""') + '"'
        counts[table] = _scalar_int(conn, f"SELECT COUNT(*) FROM {quoted}")
    return counts


def _last_audit(conn: sqlite3.Connection, action: str | None) -> datetime | None:
    sql = "SELECT MAX(occurred_at) FROM audit_log"
    params: tuple[object, ...] = ()
    if action is not None:
        sql += " WHERE action = ?"
        params = (action,)
    row = conn.execute(sql, params).fetchone()
    return stored_datetime(str(row[0])) if row is not None and row[0] else None


class HealthStore:
    """Health and metrics over one database file, opened read-only."""

    def __init__(self, path: Path) -> None:
        self._path = path

    def check(self, *, now: datetime | None = None) -> HealthReport:
        checked_at = now or utc_now()
        if not self._path.is_file():
            return classify_health(HealthFacts(
                checked_at=checked_at, build_schema_version=CURRENT_SCHEMA_VERSION,
                unreadable_reason=f"database_missing: {self._path}"))
        try:
            with _read_only(self._path) as conn:
                facts = self._gather(conn, checked_at)
        except sqlite3.Error as exc:
            facts = HealthFacts(
                checked_at=checked_at, build_schema_version=CURRENT_SCHEMA_VERSION,
                unreadable_reason=f"database_unreadable: {exc}")
        return classify_health(facts)

    def _gather(self, conn: sqlite3.Connection, checked_at: datetime) -> HealthFacts:
        counts = _table_counts(conn)
        schema_version: int | None = None
        if "schema_migrations" in counts:
            schema_version = _scalar_int(
                conn, "SELECT COALESCE(MAX(version), 0) FROM schema_migrations")
        audit_last = backup_last = None
        if "audit_log" in counts:
            audit_last = _last_audit(conn, None)
            backup_last = _last_audit(conn, "backup.create")
        return HealthFacts(
            checked_at=checked_at,
            integrity_messages=tuple(
                str(row[0]) for row in conn.execute("PRAGMA integrity_check")),
            foreign_key_violations=len(
                conn.execute("PRAGMA foreign_key_check").fetchall()),
            schema_version=schema_version,
            build_schema_version=CURRENT_SCHEMA_VERSION,
            journal_mode=_pragma_text(conn, "journal_mode"),
            page_count=_pragma_int(conn, "page_count"),
            freelist_count=_pragma_int(conn, "freelist_count"),
            page_size=_pragma_int(conn, "page_size"),
            table_counts=counts, audit_last_at=audit_last, backup_last_at=backup_last)

    def metrics(self, *, now: datetime | None = None) -> MetricsSnapshot:
        if not self._path.is_file():
            raise StorageError(f"database {self._path} does not exist",
                               code="database_missing")
        try:
            with _read_only(self._path) as conn:
                return self._snapshot(conn, now or utc_now())
        except sqlite3.Error as exc:
            raise StorageError(f"database {self._path} is unusable: {exc}",
                               code="database_unusable") from exc

    def _snapshot(self, conn: sqlite3.Connection, taken_at: datetime) -> MetricsSnapshot:
        units = {status.value: 0 for status in ComponentStatus}
        for status, counted in conn.execute(
                "SELECT status, COUNT(*) FROM component_units GROUP BY status"):
            units[str(status)] = int(counted)
        closed = tuple(status.value for status in OrderStatus if not status.is_open)
        pending = (" FROM recall_units r JOIN component_units u"
                   " ON u.unit_id = r.unit_id WHERE u.status = ?")
        quarantined = (ComponentStatus.QUARANTINED.value,)
        return MetricsSnapshot(
            taken_at=taken_at,
            donors=_scalar_int(conn, "SELECT COUNT(*) FROM donors"),
            donations=_scalar_int(conn, "SELECT COUNT(*) FROM donations"),
            units_by_status=units,
            open_orders=_scalar_int(
                conn, "SELECT COUNT(*) FROM hospital_orders"
                      " WHERE status NOT IN (?, ?)", closed),
            total_orders=_scalar_int(conn, "SELECT COUNT(*) FROM hospital_orders"),
            pending_recalls=_scalar_int(
                conn, "SELECT COUNT(DISTINCT r.recall_id)" + pending, quarantined),
            pending_recall_units=_scalar_int(
                conn, "SELECT COUNT(*)" + pending, quarantined),
            open_lookbacks=_scalar_int(
                conn, "SELECT COUNT(*) FROM lookback_cases WHERE status = 'open'"),
            audit_rows=_scalar_int(conn, "SELECT COUNT(*) FROM audit_log"))
