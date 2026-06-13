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

import os
import shutil
import sqlite3
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path

from veinline.backup import CURRENT_SCHEMA_VERSION, table_counts
from veinline.components import ComponentStatus
from veinline.errors import StorageError, VeinlineError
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


def _first_value(conn: sqlite3.Connection, sql: str,
                 params: tuple[object, ...] = ()) -> object:
    row = conn.execute(sql, params).fetchone()
    return row[0] if row is not None else None


def _scalar_int(conn: sqlite3.Connection, sql: str,
                params: tuple[object, ...] = ()) -> int:
    value = _first_value(conn, sql, params)
    return int(str(value)) if value is not None else 0


def _schema_version(conn: sqlite3.Connection) -> int:
    return _scalar_int(
        conn, "SELECT COALESCE(MAX(version), 0) FROM schema_migrations")


def _pragma(conn: sqlite3.Connection, name: str) -> object:
    return _first_value(conn, f"PRAGMA {name}")


def _last_audit(conn: sqlite3.Connection, action: str | None) -> datetime | None:
    sql = "SELECT MAX(occurred_at) FROM audit_log"
    params: tuple[object, ...] = ()
    if action is not None:
        sql += " WHERE action = ?"
        params = (action,)
    value = _first_value(conn, sql, params)
    return stored_datetime(str(value)) if value else None


def _writable(directory: Path) -> bool:
    """Probe by creating and removing a scratch file, not by mode bits.

    Mode bits lie under ACLs, read-only mounts, and root; an actual
    create is the only honest answer, and the probe file is removed
    before returning so the check leaves no trace.
    """
    if not directory.is_dir():
        return False
    probe = directory / f".veinline-health-probe-{os.getpid()}"
    try:
        probe.write_bytes(b"")
    except OSError:
        return False
    probe.unlink(missing_ok=True)
    return True


class HealthStore:
    """Health and metrics over one database file, opened read-only."""

    def __init__(self, path: Path) -> None:
        self._path = path

    @contextmanager
    def _existing(self) -> Iterator[sqlite3.Connection]:
        if not self._path.is_file():
            raise StorageError(f"database_missing: {self._path}",
                               code="database_missing")
        with _read_only(self._path) as conn:
            yield conn

    def check(self, *, now: datetime | None = None) -> HealthReport:
        checked_at = now or utc_now()
        try:
            with self._existing() as conn:
                facts = self._gather(conn, checked_at)
        except StorageError as exc:
            return self._failed(checked_at, exc.message)
        except (sqlite3.Error, VeinlineError, ValueError) as exc:
            # Tampered contents (a garbage audit timestamp, a text
            # schema version) are a failed health answer too, never
            # an exception escaping the check that exists to report
            # exactly this state.
            return self._failed(checked_at, f"database_unreadable: {exc}")
        return classify_health(facts)

    def _failed(self, checked_at: datetime, reason: str) -> HealthReport:
        data_writable, temp_writable, free = self._environment()
        return classify_health(HealthFacts(
            checked_at=checked_at, build_schema_version=CURRENT_SCHEMA_VERSION,
            unreadable_reason=reason, data_dir_writable=data_writable,
            temp_dir_writable=temp_writable, disk_free_bytes=free))

    def _environment(self) -> tuple[bool, bool, int | None]:
        data_dir = self._path.resolve().parent
        try:
            free: int | None = shutil.disk_usage(data_dir).free
        except OSError:
            free = None
        return (_writable(data_dir),
                _writable(Path(tempfile.gettempdir())), free)

    def _gather(self, conn: sqlite3.Connection, checked_at: datetime) -> HealthFacts:
        counts = table_counts(conn)
        data_writable, temp_writable, free = self._environment()
        schema_version: int | None = None
        if "schema_migrations" in counts:
            schema_version = _schema_version(conn)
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
            journal_mode=str(_pragma(conn, "journal_mode") or ""),
            page_count=int(str(_pragma(conn, "page_count") or 0)),
            freelist_count=int(str(_pragma(conn, "freelist_count") or 0)),
            page_size=int(str(_pragma(conn, "page_size") or 0)),
            table_counts=counts, audit_last_at=audit_last, backup_last_at=backup_last,
            data_dir_writable=data_writable, temp_dir_writable=temp_writable,
            disk_free_bytes=free)

    def metrics(self, *, now: datetime | None = None) -> MetricsSnapshot:
        try:
            with self._existing() as conn:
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
            audit_rows=_scalar_int(conn, "SELECT COUNT(*) FROM audit_log"),
            schema_version=_schema_version(conn))
