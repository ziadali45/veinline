"""SQLite persistence: migrations, transactions, and the audit trail.

One transaction boundary per multi-row write: callers open
``store.transaction()`` and every write inside it, including the audit
row, commits or rolls back together. Nested calls join the outer
transaction instead of committing early.
"""

from __future__ import annotations

import sqlite3
import stat
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import date
from pathlib import Path
from types import TracebackType

from veinline.blood import BloodGroup
from veinline.donors import Donor, validate_donor
from veinline.errors import NotFoundError, StorageError
from veinline.failures import block, reject
from veinline.migrations import MIGRATIONS
from veinline.records import from_row
from veinline.timeutil import format_datetime, utc_now
from veinline.validation import require_text, validate_page


def _split_statements(script: str) -> tuple[str, ...]:
    statements: list[str] = []
    buffer = ""
    for line in script.splitlines():
        buffer += line + "\n"
        if sqlite3.complete_statement(buffer):
            statements.append(buffer.strip())
            buffer = ""
    if buffer.strip():
        raise StorageError("migration script ends with an incomplete statement")
    return tuple(statements)


def require_actor(actor: str) -> str:
    return require_text(actor, "actor", code="blank_actor",
                        message="every mutation requires a non-blank actor for the audit trail")


class Store:
    """A Veinline database file and the operations allowed on it."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self._depth = 0
        self._owner_thread = threading.get_ident()
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            self._conn = sqlite3.connect(path, isolation_level=None)
            self._conn.row_factory = sqlite3.Row
            self._conn.execute("PRAGMA foreign_keys = ON")
            self._conn.execute("PRAGMA journal_mode = WAL")
        except (OSError, sqlite3.Error) as exc:
            raise StorageError(f"cannot open database {path}: {exc}") from exc
        self._migrate()
        self._restrict_permissions()

    def _restrict_permissions(self) -> None:
        """Keep the database and its WAL sidecars owner-only (0600).

        The database holds donor health records. WAL mode writes
        ``-wal``/``-shm`` files beside it with default permissions, so
        all three are narrowed after migration creates them; an
        existing database with wider permissions is narrowed too,
        never widened.
        """
        for suffix in ("", "-wal", "-shm"):
            sidecar = self.path.with_name(self.path.name + suffix)
            if sidecar.exists():
                sidecar.chmod(stat.S_IRUSR | stat.S_IWUSR)

    def backup_into(self, destination: sqlite3.Connection) -> None:
        """Copy this database into ``destination`` via the backup API.

        SQLite's online backup takes a consistent snapshot even while
        the source is in WAL mode, unlike copying the file, which can
        miss pages still living in the ``-wal`` sidecar.
        """
        self._check_thread()
        self._conn.backup(destination)

    def close(self) -> None:
        self._conn.close()

    def __enter__(self) -> Store:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        self.close()

    # -- schema ---------------------------------------------------------

    def _migrate(self) -> None:
        try:
            self._conn.execute(
                "CREATE TABLE IF NOT EXISTS schema_migrations "
                "(version INTEGER PRIMARY KEY, applied_at TEXT NOT NULL)"
            )
            applied = {
                int(row[0]) for row in self._conn.execute("SELECT version FROM schema_migrations")
            }
            expected = [version for version, _ in MIGRATIONS]
            if expected != sorted(expected) or len(set(expected)) != len(expected):
                raise StorageError("migration list is not contiguous and increasing")
            unknown = applied - set(expected)
            if unknown:
                raise StorageError(
                    f"database has migrations this build does not know: {sorted(unknown)}"
                )
            for version, script in MIGRATIONS:
                if version in applied:
                    continue
                with self.transaction():
                    # executescript would commit the surrounding
                    # transaction first, so statements run one by one.
                    for statement in _split_statements(script):
                        self._conn.execute(statement)
                    self._conn.execute(
                        "INSERT INTO schema_migrations (version, applied_at) VALUES (?, ?)",
                        (version, format_datetime(utc_now())),
                    )
        except sqlite3.Error as exc:
            raise StorageError(f"migration failed: {exc}") from exc

    @property
    def schema_version(self) -> int:
        row = self._conn.execute("SELECT COALESCE(MAX(version), 0) FROM schema_migrations")
        return int(row.fetchone()[0])

    # -- transactions ---------------------------------------------------

    def _check_thread(self) -> None:
        """A Store wraps one connection and is single-threaded by design.

        Cross-thread use would corrupt the transaction depth counter,
        so it fails typed here instead of surfacing sqlite3's raw
        ProgrammingError midway through a write.
        """
        if threading.get_ident() != self._owner_thread:
            raise StorageError("store used from a thread other than its creator")

    @contextmanager
    def transaction(self) -> Iterator[None]:
        self._check_thread()
        if self._depth > 0:
            self._depth += 1
            try:
                yield
            finally:
                self._depth -= 1
            return
        self._conn.execute("BEGIN IMMEDIATE")
        self._depth = 1
        try:
            yield
        except BaseException:
            self._conn.execute("ROLLBACK")
            raise
        else:
            self._conn.execute("COMMIT")
        finally:
            self._depth = 0

    def audit_now(
        self, actor: str, action: str, entity_type: str, entity_id: str, detail: str
    ) -> None:
        """Audit a completed side effect in its own transaction.

        For actions whose work happens outside the database (a backup
        or export file written), the audit row is the only write.
        """
        with self.transaction():
            self.audit(actor, action, entity_type, entity_id, detail)

    def audit(self, actor: str, action: str, entity_type: str, entity_id: str, detail: str) -> None:
        self.execute(
            "INSERT INTO audit_log (occurred_at, actor, action, entity_type, entity_id, detail)"
            " VALUES (?, ?, ?, ?, ?, ?)",
            (format_datetime(utc_now()), actor, action, entity_type, entity_id, detail),
        )

    # -- shared persistence helpers for the repository modules ----------
    # Repositories (donations, components, testing, inventory) are part
    # of the persistence layer: they issue literal SQL with bound
    # parameters through these helpers and never touch the connection
    # directly, so transaction and error handling stay in one place.

    def query(self, sql: str, params: tuple[object, ...] = ()) -> list[sqlite3.Row]:
        self._check_thread()
        return self._conn.execute(sql, params).fetchall()

    def query_one(self, sql: str, params: tuple[object, ...] = ()) -> sqlite3.Row | None:
        self._check_thread()
        row: sqlite3.Row | None = self._conn.execute(sql, params).fetchone()
        return row

    def execute(self, sql: str, params: tuple[object, ...] = ()) -> int:
        """Run one write statement; returns the affected row count."""
        self._check_thread()
        return self._conn.execute(sql, params).rowcount

    def scalar(self, sql: str, params: tuple[object, ...] = ()) -> object:
        row = self.query_one(sql, params)
        return None if row is None else row[0]

    def exists(self, sql: str, params: tuple[object, ...] = ()) -> bool:
        return self.query_one(sql, params) is not None

    # -- donors ---------------------------------------------------------

    def add_donor(self, donor: Donor, *, actor: str, today: date | None = None) -> Donor:
        actor = require_actor(actor)
        validate_donor(donor, today=today or date.today())
        try:
            with self.transaction():
                if self.exists("SELECT 1 FROM donors WHERE donor_id = ?", (donor.donor_id,)):
                    block(f"donor {donor.donor_id} already exists", "duplicate_donor")
                self.execute(
                    "INSERT INTO donors (donor_id, full_name, blood_group, date_of_birth,"
                    " sex, weight_kg, contact, deferred_until, deferral_reason,"
                    " permanently_deferred) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        donor.donor_id, donor.full_name.strip(), donor.blood_group.value,
                        donor.date_of_birth.isoformat(), donor.sex.value, donor.weight_kg,
                        donor.contact,
                        donor.deferred_until.isoformat() if donor.deferred_until else None,
                        donor.deferral_reason, int(donor.permanently_deferred),
                    ),
                )
                self.audit(actor, "donor.add", "donor", donor.donor_id, donor.blood_group.value)
        except sqlite3.Error as exc:
            raise StorageError(f"cannot add donor: {exc}") from exc
        return donor

    def update_donor_deferral(
        self, donor_id: str, *, deferred_until: date | None, reason: str,
        permanently_deferred: bool, actor: str,
    ) -> Donor:
        """Replace a donor's deferral state, audited in the same transaction.

        Clearing a deferral is the same write with ``deferred_until``
        None and ``permanently_deferred`` False; the reason is kept so
        the record shows why the donor had been deferred.
        """
        actor = require_actor(actor)
        if (deferred_until is not None or permanently_deferred) and not reason.strip():
            reject("a deferral requires a recorded reason", "deferral_without_reason")
        try:
            with self.transaction():
                self.get_donor(donor_id)
                self.execute(
                    "UPDATE donors SET deferred_until = ?, deferral_reason = ?,"
                    " permanently_deferred = ? WHERE donor_id = ?",
                    (
                        deferred_until.isoformat() if deferred_until else None, reason.strip(),
                        int(permanently_deferred), donor_id,
                    ),
                )
                if permanently_deferred:
                    detail = "permanent"
                elif deferred_until:
                    detail = deferred_until.isoformat()
                else:
                    detail = "cleared"
                self.audit(actor, "donor.deferral", "donor", donor_id, detail)
                return self.get_donor(donor_id)
        except sqlite3.Error as exc:
            raise StorageError(f"cannot update donor deferral: {exc}") from exc

    def get_donor(self, donor_id: str) -> Donor:
        row = self.query_one("SELECT * FROM donors WHERE donor_id = ?", (donor_id,))
        if row is None:
            raise NotFoundError(f"donor {donor_id} not found", code="donor_not_found")
        return from_row(Donor, row)

    def list_donors(
        self, *, blood_group: BloodGroup | None = None, limit: int = 100, offset: int = 0
    ) -> tuple[Donor, ...]:
        validate_page(limit, offset)
        group_value = blood_group.value if blood_group else None
        rows = self.query(
            "SELECT * FROM donors WHERE (? IS NULL OR blood_group = ?)"
            " ORDER BY donor_id LIMIT ? OFFSET ?", (group_value, group_value, limit, offset))
        return tuple(from_row(Donor, row) for row in rows)

    def count_donors(self) -> int:
        counted = self.scalar("SELECT COUNT(*) FROM donors")
        return counted if isinstance(counted, int) else 0

    def audit_trail(self, entity_type: str, entity_id: str) -> tuple[dict[str, str], ...]:
        rows = self.query(
            "SELECT occurred_at, actor, action, detail FROM audit_log"
            " WHERE entity_type = ? AND entity_id = ? ORDER BY audit_id",
            (entity_type, entity_id),
        )
        return tuple({"occurred_at": str(row["occurred_at"]), "actor": str(row["actor"]),
                      "action": str(row["action"]), "detail": str(row["detail"])}
                     for row in rows)
