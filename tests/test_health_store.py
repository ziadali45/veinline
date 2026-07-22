"""Health/metrics queries against a seeded database, exact counts."""

from __future__ import annotations

import sqlite3
from datetime import timedelta
from fractions import Fraction
from pathlib import Path

from conftest import ACTOR, NOW, TODAY, make_donor, refused, seed_donation, seed_unit
from veinline.backup import CURRENT_SCHEMA_VERSION, create_backup
from veinline.health import HealthReport, HealthStatus
from veinline.health_store import HealthStore
from veinline.store import Store
from veinline.timeutil import format_datetime

STAMP = format_datetime(NOW)


def seed_service(store: Store) -> None:
    """Two donors/donations, four units, two orders, one pending recall."""
    seed_donation(store, "DON-1", donor_id="D-1")
    seed_donation(store, "DON-2", donor_id="D-2")
    seed_unit(store, "U-1", "DON-1", status="available")
    seed_unit(store, "U-2", "DON-1", status="available")
    seed_unit(store, "U-3", "DON-2", status="quarantined")
    seed_unit(store, "U-4", "DON-2", status="issued")
    store.execute("INSERT INTO hospitals (hospital_id, name) VALUES ('H-1', 'General')")
    for order_id, status in (("O-1", "placed"), ("O-2", "completed")):
        store.execute(
            "INSERT INTO hospital_orders (order_id, hospital_id, status, urgency,"
            " placed_at, required_by, placed_by) VALUES (?, 'H-1', ?, 'routine', ?, ?, ?)",
            (order_id, status, STAMP, STAMP, ACTOR))
    store.execute(
        "INSERT INTO adverse_events (event_id, unit_id, hospital_id, reported_at,"
        " onset_timing, reaction_type, severity, imputability, outcome, description)"
        " VALUES ('E-1', 'U-4', 'H-1', ?, 'during', 'haemolytic', 'severe',"
        " 'definite', 'recovering', 'seeded')", (STAMP,))
    store.execute(
        "INSERT INTO recalls (recall_id, event_id, initiated_at, initiated_by, reason)"
        " VALUES ('R-1', 'E-1', ?, ?, 'definite_haemolytic')", (STAMP, ACTOR))
    store.execute(
        "INSERT INTO recall_units (recall_id, unit_id, previous_status, quarantined_at)"
        " VALUES ('R-1', 'U-3', 'available', ?)", (STAMP,))
    store.execute(
        "INSERT INTO lookback_cases (case_id, donor_id, trigger_donation_id,"
        " prior_donation_id, test_code, status, created_at)"
        " VALUES ('LB-1', 'D-1', 'DON-2', 'DON-1', 'hiv', 'open', ?)", (STAMP,))


def test_metrics_exact_counts_on_seeded_database(store: Store) -> None:
    seed_service(store)
    snapshot = HealthStore(store.path).metrics(now=NOW)
    assert snapshot.donors == 2
    assert snapshot.donations == 2
    assert snapshot.units_by_status == {
        "quarantined": 1, "available": 2, "reserved": 0, "issued": 1,
        "return_quarantine": 0, "discarded": 0, "expired": 0, "pooled": 0, "split": 0}
    assert snapshot.total_units == 4
    assert snapshot.available_share == Fraction(1, 2)
    assert snapshot.open_orders == 1
    assert snapshot.total_orders == 2
    assert snapshot.open_order_share == Fraction(1, 2)
    assert snapshot.pending_recalls == 1
    assert snapshot.pending_recall_units == 1
    assert snapshot.open_lookbacks == 1
    assert snapshot.audit_rows == 2  # the two donor.add rows
    assert snapshot.schema_version == CURRENT_SCHEMA_VERSION


def test_check_ok_after_backup_and_degraded_before(store: Store, tmp_path: Path) -> None:
    seed_service(store)
    before = HealthStore(store.path).check(now=NOW + timedelta(hours=1))
    assert before.status is HealthStatus.DEGRADED
    assert before.reasons == ("backup_never_recorded",)
    assert before.schema_version == CURRENT_SCHEMA_VERSION
    assert before.build_schema_version == CURRENT_SCHEMA_VERSION
    assert before.journal_mode == "wal"
    assert before.integrity_messages == ("ok",)
    assert before.foreign_key_violations == 0
    assert before.table_counts["donors"] == 2
    assert before.table_counts["component_units"] == 4
    assert before.page_count > 0
    assert before.database_bytes == before.page_count * before.page_size
    create_backup(store, tmp_path / "backup.db", actor=ACTOR)
    after = HealthStore(store.path).check()
    assert after.status is HealthStatus.OK
    assert after.reasons == ()
    assert after.backup_last_at is not None
    assert after.audit_last_at is not None
    assert after.audit_age_seconds is not None and after.audit_age_seconds >= 0


def test_check_fresh_database_reports_missing_audit_and_backup(store: Store) -> None:
    report = HealthStore(store.path).check(now=NOW)
    assert report.status is HealthStatus.DEGRADED
    assert report.reasons == ("audit_never_recorded", "backup_never_recorded")
    assert report.table_counts["donors"] == 0
    assert report.total_rows == CURRENT_SCHEMA_VERSION  # schema_migrations only


def test_check_does_not_mutate_the_database(store: Store) -> None:
    store.add_donor(make_donor(), actor=ACTOR, today=TODAY)
    health = HealthStore(store.path)
    first, second = health.check(now=NOW), health.check(now=NOW)
    assert first.table_counts == second.table_counts
    assert first.table_counts["audit_log"] == 1


def test_missing_and_corrupt_databases_fail_cleanly(tmp_path: Path) -> None:
    missing = HealthStore(tmp_path / "absent.db")
    report = missing.check(now=NOW)
    assert (report.status, report.status.exit_code) == (HealthStatus.FAILED, 2)
    assert report.reasons[0].startswith("database_missing: ")
    refused("database_missing", lambda: missing.metrics(now=NOW))
    corrupt_path = tmp_path / "corrupt.db"
    corrupt_path.write_bytes(b"this is not a sqlite database" * 64)
    corrupt = HealthStore(corrupt_path)
    report = corrupt.check(now=NOW)
    assert report.status is HealthStatus.FAILED
    assert report.reasons[0].startswith("database_unreadable: ")
    refused("database_unusable", lambda: corrupt.metrics(now=NOW))


# --- Tampered or stale databases: degraded/failed, never a crash ---



def _backed_up(store: Store, tmp_path: Path) -> None:
    store.add_donor(make_donor(), actor=ACTOR, today=TODAY)
    create_backup(store, tmp_path / "backup.db", actor=ACTOR)
    assert HealthStore(store.path).check().status is HealthStatus.OK


def _tamper(path: Path, sql: str) -> None:
    conn = sqlite3.connect(path)
    try:
        conn.execute("PRAGMA foreign_keys = OFF")
        conn.execute(sql)
        conn.commit()
    finally:
        conn.close()


def _tampered_report(store: Store, tmp_path: Path, sql: str, *,
                     now: object = None) -> HealthReport:
    """Back up a healthy service, tamper with it, then check health."""
    _backed_up(store, tmp_path)
    _tamper(store.path, sql)
    return HealthStore(store.path).check(now=now)  # type: ignore[arg-type]


def test_stale_audit_and_backup_degrade_with_exact_reasons(
        store: Store, tmp_path: Path) -> None:
    report = _tampered_report(
        store, tmp_path,
        "UPDATE audit_log SET occurred_at = '2026-12-01T09:30:00+00:00'", now=NOW)
    assert (report.status, report.status.exit_code, report.reasons) == (
        HealthStatus.DEGRADED, 1,
        ("audit_stale: last 2026-12-01T09:30:00+00:00, limit 7 days",
         "backup_stale: last 2026-12-01T09:30:00+00:00, limit 7 days"))
    assert (report.integrity_messages, report.schema_version) == (
        ("ok",), CURRENT_SCHEMA_VERSION)


def test_schema_behind_build_degrades(store: Store, tmp_path: Path) -> None:
    report = _tampered_report(
        store, tmp_path, "DELETE FROM schema_migrations WHERE version ="
        " (SELECT MAX(version) FROM schema_migrations)")
    assert (report.status, report.schema_version, report.reasons) == (
        HealthStatus.DEGRADED, CURRENT_SCHEMA_VERSION - 1,
        (f"schema_behind_build: {CURRENT_SCHEMA_VERSION - 1}"
         f" < {CURRENT_SCHEMA_VERSION}",))


def test_foreign_key_tampering_fails_integrity_still_ok(
        store: Store, tmp_path: Path) -> None:
    report = _tampered_report(
        store, tmp_path,
        "INSERT INTO recall_units (recall_id, unit_id, previous_status,"
        " quarantined_at) VALUES ('R-X', 'U-X', 'available',"
        " '2026-12-24T09:30:00+00:00')")
    assert (report.status, report.foreign_key_violations,
            report.integrity_messages, report.reasons) == (
        HealthStatus.FAILED, 2, ("ok",), ("foreign_key_violations: 2",))


def test_garbage_audit_timestamp_fails_not_crashes(
        store: Store, tmp_path: Path) -> None:
    report = _tampered_report(
        store, tmp_path, "UPDATE audit_log SET occurred_at = 'garbage'", now=NOW)
    assert (report.status, report.reasons[0].startswith(
        "database_unreadable: stored timestamp must be an ISO datetime")) == (
        HealthStatus.FAILED, True)


def test_empty_file_fails_with_schema_missing(tmp_path: Path) -> None:
    empty = tmp_path / "empty.db"
    empty.write_bytes(b"")
    report = HealthStore(empty).check(now=NOW)
    assert (report.status, report.schema_version) == (HealthStatus.FAILED, None)
    assert {"schema_version_missing: no migrations applied",
            "database_has_no_pages"} <= set(report.reasons)


def test_check_reports_writable_environment_on_healthy_database(
        store: Store) -> None:
    report = HealthStore(store.path).check(now=NOW)
    assert report.data_dir_writable is True
    assert report.temp_dir_writable is True
    assert report.disk_free_bytes is not None and report.disk_free_bytes > 0
    assert not list(store.path.parent.glob(".veinline-health-probe-*"))


def test_check_under_a_regular_file_reports_unwritable_data_dir(
        tmp_path: Path) -> None:
    blocker = tmp_path / "blocker"
    blocker.write_bytes(b"not a directory")
    report = HealthStore(blocker / "veinline.db").check(now=NOW)
    assert report.status is HealthStatus.FAILED
    assert report.data_dir_writable is False
    assert ("data_dir_not_writable: database directory rejects writes"
            in report.reasons)
