"""Backup creation, manifest, and verification."""

from __future__ import annotations

import json
import stat
from pathlib import Path

from conftest import ACTOR, refused
from veinline.backup import create_backup, manifest_path, restore_backup, verify_backup
from veinline.hospital_store import HospitalStore
from veinline.orders import Hospital
from veinline.store import Store


def seeded_backup(store_with_donor: Store, tmp_path: Path) -> Path:
    HospitalStore(store_with_donor).create_hospital(
        Hospital("H-1", "General"), actor=ACTOR)
    target = tmp_path / "backups" / "service-backup.db"
    report = create_backup(store_with_donor, target, actor=ACTOR)
    assert report.ok, report.problems
    return target


def test_create_and_verify_round_trip(store_with_donor: Store, tmp_path: Path) -> None:
    target = seeded_backup(store_with_donor, tmp_path)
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


def test_overwrite_refused_unless_forced(store_with_donor: Store, tmp_path: Path) -> None:
    target = seeded_backup(store_with_donor, tmp_path)
    refused("backup_exists",
            lambda: create_backup(store_with_donor, target, actor=ACTOR))
    assert create_backup(store_with_donor, target, actor=ACTOR, force=True).ok


def test_blank_actor_and_live_database_target_refused(
        store_with_donor: Store, tmp_path: Path) -> None:
    refused("blank_actor",
            lambda: create_backup(store_with_donor, tmp_path / "b.db", actor=" "))
    refused("backup_target_is_source",
            lambda: create_backup(store_with_donor, store_with_donor.path, actor=ACTOR))


def test_corrupt_backup_fails_verification(store_with_donor: Store, tmp_path: Path) -> None:
    target = seeded_backup(store_with_donor, tmp_path)
    with target.open("ab") as handle:
        handle.write(b"tampered")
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


def test_tampered_manifest_counts_fail_verification(
        store_with_donor: Store, tmp_path: Path) -> None:
    target = seeded_backup(store_with_donor, tmp_path)
    sidecar = manifest_path(target)
    manifest = json.loads(sidecar.read_text(encoding="utf-8"))
    manifest["table_counts"]["donors"] = 99
    sidecar.write_text(json.dumps(manifest), encoding="utf-8")
    report = verify_backup(target)
    assert not report.ok
    assert any(problem.startswith("table_counts_mismatch") for problem in report.problems)


def test_restore_round_trip_exact_counts(store_with_donor: Store, tmp_path: Path) -> None:
    target = seeded_backup(store_with_donor, tmp_path)
    restored_path = tmp_path / "restored" / "service.db"
    report = restore_backup(target, restored_path, actor=ACTOR)
    assert report.ok and report.path == str(restored_path)
    assert stat.S_IMODE(restored_path.stat().st_mode) == 0o600
    with Store(restored_path) as restored:
        assert restored.count_donors() == report.table_counts["donors"] == 1
        assert HospitalStore(restored).get_hospital("H-1").name == "General"
        assert restored.schema_version == report.schema_version


def test_restore_refuses_existing_target_unless_forced(
        store_with_donor: Store, tmp_path: Path) -> None:
    target = seeded_backup(store_with_donor, tmp_path)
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


def test_restore_refuses_corrupt_backup_and_itself(
        store_with_donor: Store, tmp_path: Path) -> None:
    target = seeded_backup(store_with_donor, tmp_path)
    with target.open("ab") as handle:
        handle.write(b"tampered")
    restored_path = tmp_path / "restored.db"
    refused("backup_invalid", lambda: restore_backup(target, restored_path, actor=ACTOR))
    assert not restored_path.exists()
    refused("restore_target_is_backup",
            lambda: restore_backup(target, target, actor=ACTOR, force=True))
    refused("blank_actor", lambda: restore_backup(target, restored_path, actor=""))
