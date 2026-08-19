"""Consistent database backup, verification, and restore.

A backup is a SQLite snapshot taken through the online backup API
(never a file copy, which can miss WAL pages) plus a manifest
sidecar ``<backup>.manifest.json`` recording the schema version,
per-table row counts, size, and SHA-256 of the snapshot. Both files
are owner-only (0600), like the database itself: a backup carries
every donor record the database does. Verification re-checks
integrity, foreign keys, schema compatibility, and the manifest
against the bytes on disk, so a truncated or tampered backup is
refused before a restore is attempted, not discovered during one.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import sqlite3
import stat
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

from veinline.errors import StorageError
from veinline.failures import block
from veinline.migrations import MIGRATIONS
from veinline.store import Store, require_actor
from veinline.timeutil import format_datetime, utc_now

BACKUP_FORMAT = "veinline-backup"
BACKUP_FORMAT_VERSION = 1
CURRENT_SCHEMA_VERSION = max(version for version, _ in MIGRATIONS)


@dataclass(frozen=True)
class BackupReport:
    path: str
    ok: bool
    problems: tuple[str, ...] = ()
    schema_version: int | None = None
    table_counts: dict[str, int] = field(default_factory=dict)
    sha256: str = ""
    size_bytes: int = 0
    created_at: str | None = None
    created_by: str | None = None
    manifest_path: str = ""


def manifest_path(backup_path: Path) -> Path:
    return backup_path.with_name(backup_path.name + ".manifest.json")


def _owner_only(path: Path) -> None:
    path.chmod(stat.S_IRUSR | stat.S_IWUSR)


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _table_counts(conn: sqlite3.Connection) -> dict[str, int]:
    tables = [str(row[0]) for row in conn.execute(
        "SELECT name FROM sqlite_master WHERE type = 'table'"
        " AND name NOT LIKE 'sqlite_%' ORDER BY name")]
    counts: dict[str, int] = {}
    for table in tables:
        quoted = '"' + table.replace('"', '""') + '"'
        counts[table] = int(conn.execute(f"SELECT COUNT(*) FROM {quoted}").fetchone()[0])
    return counts


def _inspect(path: Path) -> tuple[list[str], int | None, dict[str, int]]:
    """Integrity, foreign-key, schema, and count checks on a snapshot."""
    problems: list[str] = []
    schema_version: int | None = None
    counts: dict[str, int] = {}
    uri = path.resolve().as_uri() + "?mode=ro"
    try:
        conn = sqlite3.connect(uri, uri=True)
        try:
            integrity = [str(row[0]) for row in conn.execute("PRAGMA integrity_check")]
            if integrity != ["ok"]:
                problems.append("integrity_check: " + "; ".join(integrity[:3]))
            violations = conn.execute("PRAGMA foreign_key_check").fetchall()
            if violations:
                problems.append(f"foreign_key_check: {len(violations)} violation(s)")
            counts = _table_counts(conn)
            if "schema_migrations" not in counts:
                problems.append("not_a_veinline_database: no schema_migrations table")
            else:
                row = conn.execute(
                    "SELECT COALESCE(MAX(version), 0) FROM schema_migrations").fetchone()
                schema_version = int(row[0])
                if schema_version > CURRENT_SCHEMA_VERSION:
                    problems.append(
                        f"schema_version_newer_than_build: {schema_version}"
                        f" > {CURRENT_SCHEMA_VERSION}")
                elif schema_version < 1:
                    problems.append("schema_version_missing: no migrations applied")
        finally:
            conn.close()
    except sqlite3.Error as exc:
        problems.append(f"unreadable_database: {exc}")
    return problems, schema_version, counts


def _read_manifest(path: Path) -> tuple[dict[str, object] | None, list[str]]:
    sidecar = manifest_path(path)
    if not sidecar.is_file():
        return None, ["manifest_missing"]
    try:
        parsed: object = json.loads(sidecar.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return None, [f"manifest_invalid: {exc}"]
    if not isinstance(parsed, dict):
        return None, ["manifest_invalid: top level is not an object"]
    problems: list[str] = []
    if parsed.get("format") != BACKUP_FORMAT:
        problems.append("manifest_invalid: unknown format tag")
    if parsed.get("format_version") != BACKUP_FORMAT_VERSION:
        problems.append("manifest_invalid: unknown format_version")
    return parsed, problems


def verify_backup(path: Path) -> BackupReport:
    """Check a backup and its manifest; problems mean do not restore.

    A missing backup file is unusable input (``StorageError``, exit
    2); a present but corrupt or mismatched one is a negative answer
    carried in the report (``ok`` False, exit 1 at the CLI).
    """
    if not path.is_file():
        raise StorageError(f"backup {path} does not exist", code="backup_not_found")
    problems, schema_version, counts = _inspect(path)
    digest = _sha256(path)
    manifest, manifest_problems = _read_manifest(path)
    problems.extend(manifest_problems)
    created_at = created_by = None
    if manifest is not None:
        if manifest.get("sha256") != digest:
            problems.append("sha256_mismatch: backup bytes differ from the manifest")
        if manifest.get("schema_version") != schema_version:
            problems.append("schema_version_mismatch: manifest disagrees with the backup")
        if manifest.get("table_counts") != counts:
            problems.append("table_counts_mismatch: manifest disagrees with the backup")
        if manifest.get("size_bytes") != path.stat().st_size:
            problems.append("size_mismatch: manifest disagrees with the backup")
        created = manifest.get("created_at")
        created_at = created if isinstance(created, str) else None
        creator = manifest.get("created_by")
        created_by = creator if isinstance(creator, str) else None
    return BackupReport(
        path=str(path), ok=not problems, problems=tuple(problems),
        schema_version=schema_version, table_counts=counts, sha256=digest,
        size_bytes=path.stat().st_size, created_at=created_at, created_by=created_by,
        manifest_path=str(manifest_path(path)))


def _write_owner_only(path: Path, content: bytes) -> None:
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(descriptor, "wb") as handle:
        handle.write(content)
        handle.flush()
        os.fsync(handle.fileno())
    _owner_only(path)


def _temporary_sibling(target: Path) -> Path:
    descriptor, name = tempfile.mkstemp(
        dir=target.parent, prefix=f".{target.name}.", suffix=".tmp")
    os.close(descriptor)
    temporary = Path(name)
    _owner_only(temporary)
    return temporary


def atomic_write_owner_only(target: Path, content: bytes) -> None:
    """Write ``content`` to ``target`` atomically, owner-only (0600).

    Shared by backup manifests and data exports: both carry donor
    records, and neither may appear half-written at its final path.
    """
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = _temporary_sibling(target)
    try:
        _write_owner_only(temporary, content)
        temporary.replace(target)
        _owner_only(target)
    except BaseException:
        temporary.unlink(missing_ok=True)
        raise


def create_backup(store: Store, target: Path, *, actor: str, force: bool = False) -> BackupReport:
    """Snapshot ``store`` to ``target`` with its manifest sidecar.

    Refuses to overwrite an existing backup or manifest unless
    ``force``; the snapshot is built beside the target and renamed
    into place, so an interrupted backup never leaves a half-written
    file at the target path.
    """
    creator = require_actor(actor)
    if target.resolve() == store.path.resolve():
        block("backup target is the live database", "backup_target_is_source")
    sidecar = manifest_path(target)
    if not force and (target.exists() or sidecar.exists()):
        block(f"backup {target} already exists; pass --force to replace it", "backup_exists")
    temporary: Path | None = None
    manifest_temporary: Path | None = None
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        temporary = _temporary_sibling(target)
        destination = sqlite3.connect(temporary)
        try:
            store.backup_into(destination)
            destination.execute("PRAGMA journal_mode = DELETE")
            integrity = [str(row[0]) for row in destination.execute("PRAGMA integrity_check")]
            if integrity != ["ok"]:
                raise StorageError("backup failed its integrity check", code="backup_failed")
            counts = _table_counts(destination)
        finally:
            destination.close()
        _owner_only(temporary)
        manifest = {
            "format": BACKUP_FORMAT, "format_version": BACKUP_FORMAT_VERSION,
            "created_at": format_datetime(utc_now()), "created_by": creator,
            "source_database": store.path.name, "schema_version": store.schema_version,
            "sha256": _sha256(temporary), "size_bytes": temporary.stat().st_size,
            "table_counts": counts, "integrity_check": "ok",
        }
        manifest_temporary = _temporary_sibling(sidecar)
        _write_owner_only(
            manifest_temporary, (json.dumps(manifest, indent=2, sort_keys=True) + "\n").encode())
        temporary.replace(target)
        temporary = None
        manifest_temporary.replace(sidecar)
        manifest_temporary = None
        _owner_only(target)
        _owner_only(sidecar)
    except (OSError, sqlite3.Error) as exc:
        raise StorageError(f"cannot create backup {target}: {exc}", code="backup_failed") from exc
    finally:
        for leftover in (temporary, manifest_temporary):
            if leftover is not None:
                leftover.unlink(missing_ok=True)
    with store.transaction():
        store.audit(creator, "backup.create", "backup", target.name,
                    f"schema {store.schema_version}")
    return verify_backup(target)


def restore_backup(
    backup_path: Path, target: Path, *, actor: str, force: bool = False
) -> BackupReport:
    """Restore a verified backup onto ``target`` atomically.

    Verification runs first and a failed backup is refused untouched.
    An existing target (or its WAL sidecars, which belong to the old
    database and must never be replayed onto the restored one) is
    refused unless ``force``. The restored file is staged beside the
    target, checksum-checked, then renamed over it owner-only. No
    audit row is written into the restored database: that would
    change the very state being restored, so the actor is recorded
    by the caller's log instead.
    """
    require_actor(actor)
    if backup_path.resolve() == target.resolve():
        block("restore target is the backup itself", "restore_target_is_backup")
    report = verify_backup(backup_path)
    if not report.ok:
        block(f"backup failed verification: {'; '.join(report.problems)}", "backup_invalid")
    sidecars = [target.with_name(target.name + suffix) for suffix in ("-wal", "-shm")]
    if not force and (target.exists() or any(sidecar.exists() for sidecar in sidecars)):
        block(f"restore target {target} already exists; pass --force to replace it",
              "restore_target_exists")
    temporary: Path | None = None
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        temporary = _temporary_sibling(target)
        shutil.copyfile(backup_path, temporary)
        _owner_only(temporary)
        if _sha256(temporary) != report.sha256:
            raise StorageError("restored copy failed its checksum", code="restore_failed")
        for sidecar in sidecars:
            sidecar.unlink(missing_ok=True)
        temporary.replace(target)
        temporary = None
        _owner_only(target)
    except OSError as exc:
        raise StorageError(f"cannot restore {backup_path} to {target}: {exc}",
                           code="restore_failed") from exc
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
    return BackupReport(
        path=str(target), ok=True, schema_version=report.schema_version,
        table_counts=report.table_counts, sha256=report.sha256,
        size_bytes=report.size_bytes, created_at=report.created_at,
        created_by=report.created_by, manifest_path=report.manifest_path)
