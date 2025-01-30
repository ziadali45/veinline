"""CLI: equipment add, list, calibrate, maintain, overdue."""

from __future__ import annotations

from pathlib import Path

from conftest import cli_json, cli_text

ACTOR_ARGS = ("--actor", "tech-1")


def add_centrifuge(db: Path, *extra: str) -> dict[str, object]:
    return cli_json(db, 0, *ACTOR_ARGS, "equipment", "add", "--id", "EQ-1",
                    "--kind", "centrifuge", "--serial", "CF-8841", "--location", "Lab 2",
                    "--calibration-due", "2026-12-20", "--maintenance-due", "2027-01-15",
                    *extra)


def test_add_and_list_round_trip(db: Path) -> None:
    payload = add_centrifuge(db)
    item = payload["equipment"]
    assert isinstance(item, dict)
    assert item["kind"] == "centrifuge" and item["status"] == "in_service"
    listed = cli_json(db, 0, "equipment", "list", "--status", "in_service")
    assert listed["count"] == len(listed["equipment"]) == 1
    text = cli_text(db, 0, "equipment", "list", "--kind", "centrifuge")
    assert "CF-8841" in text and "calibration due 2026-12-20" in text
    assert cli_text(db, 0, "equipment", "list", "--kind", "fridge") == "no equipment found\n"


def test_overdue_exits_1_with_payload_until_calibrated(db: Path) -> None:
    add_centrifuge(db)
    report = cli_json(db, 1, "equipment", "overdue", "--on", "2026-12-24")
    assert report["count"] == 1
    entries = report["equipment"]
    assert isinstance(entries, list)
    assert entries[0]["overdue_kinds"] == ["calibration"]
    assert entries[0]["days_overdue"] == 4
    checked = cli_json(db, 0, *ACTOR_ARGS, "equipment", "calibrate", "EQ-1",
                       "--outcome", "pass", "--next-due", "2027-06-30",
                       "--at", "2026-12-24T10:00", "--notes", "within spec")
    item = checked["equipment"]
    assert isinstance(item, dict) and item["calibration_due"] == "2027-06-30"
    assert cli_json(db, 0, "equipment", "overdue", "--on", "2026-12-24")["count"] == 0


def test_failed_maintenance_quarantines_in_payload(db: Path) -> None:
    add_centrifuge(db)
    failed = cli_json(db, 0, *ACTOR_ARGS, "equipment", "maintain", "EQ-1",
                      "--outcome", "fail", "--next-due", "2027-01-08",
                      "--at", "2026-12-24T10:00", "--notes", "bearing noise")
    check, item = failed["check"], failed["equipment"]
    assert isinstance(check, dict) and isinstance(item, dict)
    assert check["outcome"] == "fail" and item["status"] == "maintenance"
    assert item["maintenance_due"] == "2027-01-15"
    text = cli_text(db, 0, "equipment", "list", "--status", "maintenance")
    assert "EQ-1" in text


def test_fridge_without_calibration_and_invalid_input(db: Path) -> None:
    fridge = cli_json(db, 0, *ACTOR_ARGS, "equipment", "add", "--id", "EQ-2", "--kind", "fridge",
                      "--serial", "FR-1", "--location", "Store",
                      "--maintenance-due", "2027-02-01")
    item = fridge["equipment"]
    assert isinstance(item, dict) and item["calibration_due"] is None
    missing_calibration = cli_json(
        db, 2, *ACTOR_ARGS, "equipment", "add", "--id", "EQ-3", "--kind", "analyser",
        "--serial", "AN-1", "--location", "Lab 1", "--maintenance-due", "2027-02-01")
    assert missing_calibration["error"] == "calibration_due_required"
    unknown = cli_json(db, 1, *ACTOR_ARGS, "equipment", "calibrate", "EQ-404",
                       "--outcome", "pass", "--next-due", "2027-06-30")
    assert unknown["error"] == "equipment_not_found"
    bad_outcome = cli_json(db, 2, *ACTOR_ARGS, "equipment", "calibrate", "EQ-2",
                           "--outcome", "marginal", "--next-due", "2027-06-30")
    assert bad_outcome["error"] == "unknown_check_outcome"
