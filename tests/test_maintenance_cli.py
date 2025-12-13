"""CLI: maintenance schedule/breakdown/summary exit contract."""

from __future__ import annotations

from pathlib import Path

import pytest

from conftest import ACTOR, assert_blank_actor, cli_json, cli_text
from veinline.roles import is_mutation


@pytest.fixture()
def seeded(db: Path) -> Path:
    cli_json(db, 0, "--actor", ACTOR, "equipment", "add", "--id", "EQ-1",
             "--kind", "analyser", "--serial", "AN-1", "--location", "Lab 2",
             "--calibration-due", "2026-12-20", "--maintenance-due", "2027-01-15")
    return db


def plan(db: Path) -> dict[str, object]:
    return cli_json(db, 0, "--actor", ACTOR, "maintenance", "plan", "--id", "SCH-1",
                    "--equipment", "EQ-1", "--task", "preventive",
                    "--last-done", "2026-11-20")


def test_plan_schedule_overdue_exit_1_then_complete(seeded: Path) -> None:
    assert plan(seeded)["schedule"]["next_due_on"] == "2026-12-20"  # type: ignore[index]
    payload = cli_json(seeded, 1, "maintenance", "schedule", "--on", "2026-12-24")
    assert payload["overdue_count"] == 1
    assert payload["schedules"][0]["state"] == "overdue_beyond_grace"  # type: ignore[index]
    assert "overdue_beyond_grace" in cli_text(seeded, 1, "maintenance", "schedule",
                                              "--on", "2026-12-24")
    done = cli_json(seeded, 0, "--actor", ACTOR, "maintenance", "complete", "SCH-1",
                    "--outcome", "pass", "--completed-on", "2026-12-24")
    assert done["completion"]["next_due_on"] == "2027-01-23"  # type: ignore[index]
    assert cli_json(seeded, 0, "maintenance", "schedule", "--on", "2026-12-24",
                    "--equipment", "EQ-1")["overdue_count"] == 0
    assert cli_json(seeded, 0, "maintenance", "schedule", "--on", "2026-12-24",
                    "--equipment", "EQ-9")["count"] == 0


def test_calibration_overdue_exit_1(seeded: Path) -> None:
    payload = cli_json(seeded, 1, "maintenance", "calibration", "--on", "2026-12-24")
    assert payload["overdue_count"] == 1
    assert payload["calibration"][0]["days_overdue"] == 4  # type: ignore[index]
    assert "EQ-1" in cli_text(seeded, 1, "maintenance", "calibration", "--on", "2026-12-24")
    assert cli_json(seeded, 0, "maintenance", "calibration", "--on", "2026-12-20")[
        "overdue_count"] == 0


def test_breakdown_record_restore_and_reliability(seeded: Path) -> None:
    recorded = cli_json(seeded, 0, "--actor", ACTOR, "maintenance", "breakdown-record",
                        "--id", "BRK-1", "--equipment", "EQ-1", "--failure-mode", "sensor",
                        "--severity", "critical", "--reported-at", "2026-12-24T08:00",
                        "--responded-at", "2026-12-24T08:30")
    assert recorded["breakdown"]["is_open"] is True  # type: ignore[index]
    payload = cli_json(seeded, 1, "maintenance", "breakdown", "--on", "2026-12-24",
                       "--window-days", "1", "--cost-per-hour-minor", "6000")
    assert payload["open_count"] == 1
    assert payload["reliability"]["downtime_minutes"] == 960  # type: ignore[index]
    assert payload["reliability"]["mttr_minutes"] is None  # type: ignore[index]
    restored = cli_json(seeded, 0, "--actor", ACTOR, "maintenance", "breakdown-restore",
                        "BRK-1", "--restored-at", "2026-12-24T10:00",
                        "--root-cause", "sensor drift")
    assert restored["breakdown"]["downtime_minutes"] == 120  # type: ignore[index]
    payload = cli_json(seeded, 0, "maintenance", "breakdown", "--on", "2026-12-24",
                       "--window-days", "1", "--equipment", "EQ-1")
    assert payload["reliability"]["mtbf_minutes"]["fraction"] == "1320"  # type: ignore[index]
    assert payload["reliability"]["availability"]["fraction"] == "11/12"  # type: ignore[index]
    assert "availability 11/12" in cli_text(seeded, 0, "maintenance", "breakdown",
                                            "--on", "2026-12-24", "--window-days", "1")


def test_parts_contracts_and_summary_attention(seeded: Path) -> None:
    plan(seeded)
    cli_json(seeded, 0, "--actor", ACTOR, "maintenance", "part-add", "--id", "PART-1",
             "--equipment-kind", "analyser", "--part-code", "LAMP-9",
             "--description", "analyser lamp", "--quantity", "1", "--reorder-level", "2",
             "--unit-cost-minor", "4500", "--lead-time-days", "7")
    parts = cli_json(seeded, 1, "maintenance", "parts")
    assert parts["low_count"] == 1
    assert parts["parts"][0]["suggested_order"] == 4  # type: ignore[index]
    cli_json(seeded, 0, "--actor", ACTOR, "maintenance", "breakdown-record",
             "--id", "BRK-1", "--equipment", "EQ-1", "--failure-mode", "mechanical",
             "--severity", "major", "--reported-at", "2026-12-24T08:00",
             "--responded-at", "2026-12-24T09:00", "--restored-at", "2026-12-24T10:00",
             "--root-cause", "worn bearing")
    used = cli_json(seeded, 0, "--actor", ACTOR, "maintenance", "part-use", "PART-1",
                    "--breakdown", "BRK-1", "--quantity", "1", "--at", "2026-12-24T09:30")
    assert used["part"]["quantity_on_hand"] == 0  # type: ignore[index]
    cli_json(seeded, 0, "--actor", ACTOR, "maintenance", "contract-add", "--id", "CON-1",
             "--equipment", "EQ-1", "--provider", "Acme Medical", "--coverage", "full",
             "--starts-on", "2026-01-01", "--ends-on", "2026-12-31",
             "--response-hours", "4", "--visits-per-year", "12",
             "--annual-cost-minor", "1200000")
    contracts = cli_json(seeded, 1, "maintenance", "contracts", "--on", "2026-12-24")
    assert contracts["noncompliant_count"] == 1  # visits short
    summary = cli_json(seeded, 1, "maintenance", "summary", "--on", "2026-12-24",
                       "--window-days", "30", "--cost-per-hour-minor", "6000")
    assert summary["needs_attention"] is True
    assert summary["overdue_schedules"] == 1 and summary["overdue_calibrations"] == 1
    assert summary["low_parts"] == ["PART-1"]
    assert "needs attention" in cli_text(seeded, 1, "maintenance", "summary",
                                         "--on", "2026-12-24")


def test_summary_clean_exit_0(db: Path) -> None:
    summary = cli_json(db, 0, "maintenance", "summary", "--on", "2026-12-24")
    assert summary["needs_attention"] is False
    assert cli_json(db, 0, "maintenance", "parts")["count"] == 0
    assert cli_json(db, 0, "maintenance", "contracts", "--on", "2026-12-24")["count"] == 0
    assert "no maintenance schedules" in cli_text(db, 0, "maintenance", "schedule",
                                                  "--on", "2026-12-24")
    assert "no calibrated equipment" in cli_text(db, 0, "maintenance", "calibration",
                                                 "--on", "2026-12-24")


def test_unusable_input_exit_2_and_blank_actor(seeded: Path) -> None:
    assert cli_json(seeded, 2, "--actor", ACTOR, "maintenance", "plan", "--id", "SCH-1",
                    "--equipment", "EQ-1", "--task", "weekly",
                    "--last-done", "2026-11-20")["error"] == "unknown_maintenance_task_kind"
    assert cli_json(seeded, 2, "maintenance", "summary", "--on", "2026-12-24",
                    "--window-days", "0")["error"] == "window_days_out_of_range"
    assert_blank_actor(seeded, "maintenance", "plan", "--id", "SCH-1", "--equipment", "EQ-1",
                       "--task", "preventive", "--last-done", "2026-11-20")


def test_read_verbs_are_reads_and_mutations_mutate() -> None:
    for verb in ("schedule", "summary", "breakdown", "calibration", "parts", "contracts"):
        assert not is_mutation([verb], "maintenance"), verb
    for verb in ("plan", "complete", "breakdown-record", "breakdown-restore",
                 "part-add", "part-use", "contract-add"):
        assert is_mutation([verb], "maintenance"), verb
