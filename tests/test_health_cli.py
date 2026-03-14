"""Health CLI: exit codes 0/1/2, JSON shape, no actor needed."""

from __future__ import annotations

import sqlite3
from pathlib import Path

from conftest import cli_json, cli_text, register_donor, run_cli
from veinline.backup import CURRENT_SCHEMA_VERSION
from veinline.roles import is_mutation


def health_of(payload: dict[str, object]) -> dict[str, object]:
    health = payload["health"]
    assert isinstance(health, dict)
    return health


def first_reason(health: dict[str, object]) -> str:
    reasons = health["reasons"]
    assert isinstance(reasons, list) and reasons
    return str(reasons[0])


def test_health_verbs_are_reads() -> None:
    assert not is_mutation(["check"], "health")
    assert not is_mutation(["metrics"], "health")


def test_check_degraded_then_ok_after_backup(db: Path, tmp_path: Path) -> None:
    register_donor(db)
    payload = cli_json(db, 1, "health", "check")
    health = health_of(payload)
    assert health["status"] == "degraded"
    assert health["reasons"] == ["backup_never_recorded"]
    assert health["journal_mode"] == "wal"
    assert health["schema_version"] == health["build_schema_version"]
    code, _ = run_cli(db, "--actor", "admin-1", "backup", "create",
                      str(tmp_path / "backup.db"))
    assert code == 0
    payload = cli_json(db, 0, "health", "check")
    health = health_of(payload)
    assert health["status"] == "ok"
    assert health["reasons"] == []
    assert health["backup_age_seconds"] is not None
    assert health["total_rows"] > 0
    text = cli_text(db, 0, "health", "check")
    assert text.startswith("health: ok\n")


def test_metrics_exact_counts_and_fractions(db: Path) -> None:
    register_donor(db)
    payload = cli_json(db, 0, "health", "metrics")
    metrics = payload["metrics"]
    assert isinstance(metrics, dict)
    assert metrics["donors"] == 1
    assert metrics["donations"] == 0
    assert metrics["total_units"] == 0
    assert metrics["available_share"] is None
    assert metrics["donations_per_donor"] == {
        "fraction": "0", "numerator": 0, "denominator": 1, "decimal": "0"}
    units = metrics["units_by_status"]
    assert isinstance(units, dict)
    assert units["available"] == 0
    assert set(units) == {"quarantined", "available", "reserved", "issued",
                          "return_quarantine", "discarded", "expired", "pooled", "split"}
    text = cli_text(db, 0, "health", "metrics")
    assert "donors: 1" in text
    assert "pending recalls: 0 (0 units)" in text


def test_check_and_metrics_on_missing_database_exit_2(tmp_path: Path) -> None:
    absent = tmp_path / "absent.db"
    payload = cli_json(absent, 2, "health", "check")
    health = health_of(payload)
    assert health["status"] == "failed"
    assert first_reason(health).startswith("database_missing: ")
    assert not absent.exists()  # the check must not create the file
    payload = cli_json(absent, 2, "health", "metrics")
    assert payload["error"] == "database_missing"


def test_check_on_corrupt_database_reports_failed_exit_2(tmp_path: Path) -> None:
    corrupt = tmp_path / "corrupt.db"
    corrupt.write_bytes(b"garbage, not sqlite" * 128)
    payload = cli_json(corrupt, 2, "health", "check")
    health = health_of(payload)
    assert health["status"] == "failed"
    assert first_reason(health).startswith("database_unreadable: ")
    text = cli_text(corrupt, 2, "health", "check")
    assert text.startswith("health: failed\n")
    assert "reason: database_unreadable: " in text
    payload = cli_json(corrupt, 2, "health", "metrics")
    assert payload["error"] == "database_unusable"


def test_check_degraded_payload_on_schema_behind_database(
        db: Path, tmp_path: Path) -> None:
    register_donor(db)
    code, _ = run_cli(db, "--actor", "admin-1", "backup", "create",
                      str(tmp_path / "backup.db"))
    assert code == 0
    conn = sqlite3.connect(db)
    conn.execute("DELETE FROM schema_migrations WHERE version ="
                 " (SELECT MAX(version) FROM schema_migrations)")
    conn.commit()
    conn.close()
    health = health_of(cli_json(db, 1, "health", "check"))
    assert health["status"] == "degraded"
    assert health["schema_version"] == CURRENT_SCHEMA_VERSION - 1
    assert health["build_schema_version"] == CURRENT_SCHEMA_VERSION
    assert health["reasons"] == [
        f"schema_behind_build: {CURRENT_SCHEMA_VERSION - 1}"
        f" < {CURRENT_SCHEMA_VERSION}"]
