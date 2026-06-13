"""Health classification boundaries and exact metrics ratios."""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timedelta, timezone
from fractions import Fraction

from veinline.health import (
    HealthFacts,
    HealthReport,
    HealthStatus,
    MetricsSnapshot,
    classify_health,
)

NOW = datetime(2026, 12, 24, 12, 0, tzinfo=timezone.utc)


def healthy_facts() -> HealthFacts:
    return HealthFacts(
        checked_at=NOW, schema_version=28, build_schema_version=28,
        journal_mode="wal", page_count=100, freelist_count=10, page_size=4096,
        table_counts={"donors": 3, "audit_log": 5},
        audit_last_at=NOW - timedelta(hours=1), backup_last_at=NOW - timedelta(days=1))


def judged(**changes: object) -> HealthReport:
    return classify_health(replace(healthy_facts(), **changes))  # type: ignore[arg-type]


def assert_verdict(report: HealthReport, status: HealthStatus,
                   reasons: tuple[str, ...]) -> None:
    assert (report.status, report.reasons) == (status, reasons)


def test_healthy_facts_classify_ok_with_exact_derived_values() -> None:
    report = classify_health(healthy_facts())
    assert report.status is HealthStatus.OK
    assert report.reasons == ()
    assert report.status.exit_code == 0
    assert report.total_rows == 8
    assert report.database_bytes == 409600
    assert report.freelist_ratio == Fraction(1, 10)
    assert report.audit_age_seconds == 3600
    assert report.backup_age_seconds == 86400


def test_integrity_and_foreign_key_failures_are_failed() -> None:
    report = judged(integrity_messages=("row 4 missing from index",),
                    foreign_key_violations=2)
    assert report.status.exit_code == 2
    assert_verdict(report, HealthStatus.FAILED, (
        "integrity_check_failed: row 4 missing from index",
        "foreign_key_violations: 2"))


def test_schema_newer_than_build_fails_but_behind_only_degrades() -> None:
    assert_verdict(judged(schema_version=29), HealthStatus.FAILED,
                   ("schema_version_newer_than_build: 29 > 28",))
    behind = judged(schema_version=27)
    assert behind.status.exit_code == 1
    assert_verdict(behind, HealthStatus.DEGRADED, ("schema_behind_build: 27 < 28",))
    assert_verdict(judged(schema_version=None), HealthStatus.FAILED,
                   ("schema_version_missing: no migrations applied",))


def test_unreadable_database_fails_without_invented_reasons() -> None:
    facts = HealthFacts(checked_at=NOW, build_schema_version=28,
                        unreadable_reason="database_unreadable: file is not a database")
    report = classify_health(facts)
    assert_verdict(report, HealthStatus.FAILED,
                   ("database_unreadable: file is not a database",))
    assert report.freelist_ratio is None
    assert report.audit_age_seconds is None
    assert report.backup_age_seconds is None


def test_degraded_reasons_cover_journal_freelist_and_recency() -> None:
    report = judged(journal_mode="delete", freelist_count=26, audit_last_at=None,
                    backup_last_at=NOW - timedelta(days=8))
    assert_verdict(report, HealthStatus.DEGRADED, (
        "journal_mode_not_wal: delete",
        "freelist_ratio_high: 13/50 of pages free",
        "audit_never_recorded",
        "backup_stale: last 2026-12-16T12:00:00+00:00, limit 7 days"))


def test_recency_and_freelist_boundaries_are_not_degraded() -> None:
    boundary = judged(freelist_count=25, audit_last_at=NOW - timedelta(days=7),
                      backup_last_at=NOW - timedelta(days=7))
    assert boundary.status is HealthStatus.OK


def test_failed_reasons_outrank_degraded_ones() -> None:
    assert_verdict(judged(foreign_key_violations=1, audit_last_at=None),
                   HealthStatus.FAILED,
                   ("foreign_key_violations: 1", "audit_never_recorded"))


def test_metrics_ratios_are_exact_fractions() -> None:
    snapshot = MetricsSnapshot(
        taken_at=NOW, donors=4, donations=6,
        units_by_status={"available": 3, "issued": 1}, open_orders=1, total_orders=4,
        pending_recalls=1, pending_recall_units=2, open_lookbacks=3, audit_rows=9,
        schema_version=59)
    assert snapshot.total_units == 4
    assert snapshot.available_share == Fraction(3, 4)
    assert snapshot.open_order_share == Fraction(1, 4)
    assert snapshot.donations_per_donor == Fraction(3, 2)


def test_metrics_ratios_are_none_on_empty_service() -> None:
    snapshot = MetricsSnapshot(
        taken_at=NOW, donors=0, donations=0, units_by_status={}, open_orders=0,
        total_orders=0, pending_recalls=0, pending_recall_units=0,
        open_lookbacks=0, audit_rows=0, schema_version=59)
    assert snapshot.total_units == 0
    assert snapshot.available_share is None
    assert snapshot.open_order_share is None
    assert snapshot.donations_per_donor is None


def test_unwritable_data_dir_fails_and_temp_or_disk_only_degrade() -> None:
    assert_verdict(judged(data_dir_writable=False), HealthStatus.FAILED,
                   ("data_dir_not_writable: database directory rejects writes",))
    assert judged(data_dir_writable=False).status.exit_code == 2
    assert_verdict(judged(temp_dir_writable=False), HealthStatus.DEGRADED,
                   ("temp_dir_not_writable: scratch space rejects writes",))
    assert_verdict(judged(disk_free_bytes=1024), HealthStatus.DEGRADED,
                   ("disk_free_low: 1024 bytes free",))
    # Boundary: exactly the floor, and unknown free space, are fine.
    assert judged(disk_free_bytes=100 * 1024 * 1024).status is HealthStatus.OK
    assert judged(disk_free_bytes=None).status is HealthStatus.OK
