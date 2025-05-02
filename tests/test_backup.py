"""Backup creation, manifest, and verification."""

from __future__ import annotations

import json
import sqlite3
import stat
from pathlib import Path

import pytest

from conftest import ACTOR, refused
from veinline.backup import (
    CURRENT_SCHEMA_VERSION,
    create_backup,
    manifest_path,
    restore_backup,
    verify_backup,
)
from veinline.hospital_store import HospitalStore
from veinline.orders import Hospital
from veinline.store import Store


def tamper(path: Path) -> None:
    with path.open("ab") as handle:
        handle.write(b"tampered")


@pytest.fixture()
def target(store_with_donor: Store, tmp_path: Path) -> Path:
    HospitalStore(store_with_donor).create_hospital(
        Hospital("H-1", "General"), actor=ACTOR)
    target = tmp_path / "backups" / "service-backup.db"
    report = create_backup(store_with_donor, target, actor=ACTOR)
    assert report.ok, report.problems
    return target


def test_create_and_verify_round_trip(target: Path, store_with_donor: Store) -> None:
    report = verify_backup(target)
    assert report.ok and report.problems == ()
    assert report.schema_version == store_with_donor.schema_version
    assert report.table_counts["donors"] == 1
    assert report.table_counts["hospitals"] == 1
    assert report.created_by == ACTOR and report.created_at
    for path in (target, manifest_path(target)):
        assert stat.S_IMODE(path.stat().st_mode) == 0o600
    manifest = json.loads(manifest_path(target).read_text(encoding="utf-8"))
    assert manifest["sha256"] == report.sha256
    assert manifest["table_counts"] == report.table_counts
    trail = store_with_donor.audit_trail("backup", target.name)
    assert trail and trail[0]["action"] == "backup.create"


def test_overwrite_refused_unless_forced(target: Path, store_with_donor: Store) -> None:
    refused("backup_exists",
            lambda: create_backup(store_with_donor, target, actor=ACTOR))
    assert create_backup(store_with_donor, target, actor=ACTOR, force=True).ok


def test_blank_actor_and_live_database_target_refused(
        store_with_donor: Store, tmp_path: Path) -> None:
    refused("blank_actor",
            lambda: create_backup(store_with_donor, tmp_path / "b.db", actor=" "))
    refused("backup_target_is_source",
            lambda: create_backup(store_with_donor, store_with_donor.path, actor=ACTOR))


def test_corrupt_backup_fails_verification(target: Path) -> None:
    tamper(target)
    report = verify_backup(target)
    assert not report.ok
    assert any(problem.startswith("sha256_mismatch") for problem in report.problems)


def test_garbage_and_missing_manifest_fail_verification(tmp_path: Path) -> None:
    garbage = tmp_path / "garbage.db"
    garbage.write_bytes(b"not a database at all")
    report = verify_backup(garbage)
    assert not report.ok
    assert "manifest_missing" in report.problems
    refused("backup_not_found", lambda: verify_backup(tmp_path / "absent.db"))


def test_tampered_manifest_counts_fail_verification(target: Path) -> None:
    sidecar = manifest_path(target)
    manifest = json.loads(sidecar.read_text(encoding="utf-8"))
    manifest["table_counts"]["donors"] = 99
    sidecar.write_text(json.dumps(manifest), encoding="utf-8")
    report = verify_backup(target)
    assert not report.ok
    assert any(problem.startswith("table_counts_mismatch") for problem in report.problems)


def test_restore_round_trip_exact_counts(target: Path, tmp_path: Path) -> None:
    restored_path = tmp_path / "restored" / "service.db"
    report = restore_backup(target, restored_path, actor=ACTOR)
    assert report.ok and report.path == str(restored_path)
    assert stat.S_IMODE(restored_path.stat().st_mode) == 0o600
    with Store(restored_path) as restored:
        assert restored.count_donors() == report.table_counts["donors"] == 1
        assert HospitalStore(restored).get_hospital("H-1").name == "General"
        assert restored.schema_version == report.schema_version


def test_restore_refuses_existing_target_unless_forced(target: Path, tmp_path: Path) -> None:
    restored_path = tmp_path / "service.db"
    restored_path.write_bytes(b"old database")
    stale_wal = tmp_path / "service.db-wal"
    stale_wal.write_bytes(b"stale")
    refused("restore_target_exists",
            lambda: restore_backup(target, restored_path, actor=ACTOR))
    assert restored_path.read_bytes() == b"old database"
    restore_backup(target, restored_path, actor=ACTOR, force=True)
    assert not stale_wal.exists()
    with Store(restored_path) as restored:
        assert restored.count_donors() == 1


def test_restore_refuses_corrupt_backup_and_itself(target: Path, tmp_path: Path) -> None:
    tamper(target)
    restored_path = tmp_path / "restored.db"
    refused("backup_invalid", lambda: restore_backup(target, restored_path, actor=ACTOR))
    assert not restored_path.exists()
    refused("restore_target_is_backup",
            lambda: restore_backup(target, target, actor=ACTOR, force=True))
    refused("blank_actor", lambda: restore_backup(target, restored_path, actor=""))


def raw_database(path: Path, *statements: str) -> Path:
    with sqlite3.connect(path) as raw_conn:
        for statement in statements:
            raw_conn.execute(statement)
    return path


def test_foreign_sqlite_database_is_not_a_veinline_backup(tmp_path: Path) -> None:
    foreign = raw_database(tmp_path / "foreign.db",
                           "CREATE TABLE widgets (widget_id INTEGER PRIMARY KEY)",
                           "INSERT INTO widgets VALUES (7)")
    report = verify_backup(foreign)
    assert report.problems == (
        "not_a_veinline_database: no schema_migrations table", "manifest_missing")
    assert report.schema_version is None and report.table_counts == {"widgets": 1}


@pytest.mark.parametrize(("version_row", "expected_version", "problem"), [
    ("", 0, "schema_version_missing: no migrations applied"),
    ("INSERT INTO schema_migrations VALUES (9999)", 9999,
     f"schema_version_newer_than_build: 9999 > {CURRENT_SCHEMA_VERSION}"),
])
def test_schema_version_outside_supported_range_reported(
        tmp_path: Path, version_row: str, expected_version: int, problem: str) -> None:
    statements = ["CREATE TABLE schema_migrations (version INTEGER)"]
    if version_row:
        statements.append(version_row)
    report = verify_backup(raw_database(tmp_path / "versioned.db", *statements))
    assert problem in report.problems and report.schema_version == expected_version


def test_foreign_key_violation_in_snapshot_reported(tmp_path: Path) -> None:
    orphan = raw_database(
        tmp_path / "orphan.db",
        "CREATE TABLE schema_migrations (version INTEGER)",
        "INSERT INTO schema_migrations VALUES (1)",
        "CREATE TABLE parents (parent_id INTEGER PRIMARY KEY)",
        "CREATE TABLE children (child_id INTEGER PRIMARY KEY,"
        " parent_id INTEGER REFERENCES parents (parent_id))",
        "INSERT INTO children VALUES (1, 99)")
    report = verify_backup(orphan)
    assert "foreign_key_check: 1 violation(s)" in report.problems
    assert report.table_counts["children"] == 1 and report.table_counts["parents"] == 0


def test_corrupt_page_fails_integrity_check(tmp_path: Path) -> None:
    damaged = tmp_path / "damaged.db"
    with sqlite3.connect(damaged) as conn:
        conn.execute("PRAGMA page_size = 4096")
        conn.execute("CREATE TABLE bulk_rows (row_id INTEGER PRIMARY KEY, payload TEXT)")
        conn.executemany("INSERT INTO bulk_rows VALUES (?, ?)",
                         [(index, "x" * 200) for index in range(200)])
    raw = bytearray(damaged.read_bytes())
    raw[4096 + 5] ^= 0xFF  # second page header: cell-content area pointer
    damaged.write_bytes(raw)
    damaged_report = verify_backup(damaged)
    assert not damaged_report.ok and any(
        problem.startswith("integrity_check:") for problem in damaged_report.problems)


def test_unreadable_and_non_object_manifests_reported(target: Path) -> None:
    manifest_file = manifest_path(target)
    manifest_file.write_text("{not json", encoding="utf-8")
    broken = verify_backup(target)
    assert len(broken.problems) == 1
    assert broken.problems[0].startswith("manifest_invalid:")
    manifest_file.write_text("[]", encoding="utf-8")
    listed = verify_backup(target)
    assert listed.problems == ("manifest_invalid: top level is not an object",)
    assert listed.created_by is None and listed.created_at is None


def test_backup_and_restore_below_a_file_fail_cleanly(
        target: Path, store_with_donor: Store, tmp_path: Path) -> None:
    blocker = tmp_path / "blocker"
    blocker.write_bytes(b"a file, not a directory")
    refused("backup_failed",
            lambda: create_backup(store_with_donor, blocker / "copy.db", actor=ACTOR))
    refused("restore_failed",
            lambda: restore_backup(target, blocker / "restored.db", actor=ACTOR))
    assert blocker.read_bytes() == b"a file, not a directory"
