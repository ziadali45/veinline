"""Apheresis CLI: exact exit codes and payloads for every command."""

from __future__ import annotations

from pathlib import Path

from conftest import ACTOR, cli_json, cli_text, register_donor, run_cli

MACHINE = ("apheresis", "machine-add", "--id", "APH-1", "--site", "North Hall",
           "--procedures", "platelet,plasma")
BOOK = ("apheresis", "book", "--id", "APT-1", "--donor", "D-1", "--machine", "APH-1",
        "--procedure", "platelet", "--starts-at", "2026-12-25T09:00", "--at", "2026-12-24T09:30")


def seeded(db: Path) -> Path:
    assert register_donor(db)[0] == 0
    assert run_cli(db, "--actor", ACTOR, *MACHINE)[0] == 0
    return db


def test_machine_add_list_and_status(db: Path) -> None:
    payload = cli_json(db, 0, "--actor", ACTOR, *MACHINE)
    machine = payload["machine"]
    assert isinstance(machine, dict)
    assert machine["procedures"] == ["platelet", "plasma"]
    assert machine["status"] == "active"
    text = cli_text(db, 0, "apheresis", "machine-list", "--procedure", "plasma")
    assert "APH-1\tNorth Hall\tactive\tplatelet,plasma" in text
    empty = cli_json(db, 0, "apheresis", "machine-list", "--site", "South Hall")
    assert empty == {"count": 0, "machines": []}
    moved = cli_json(db, 0, "--actor", ACTOR, "apheresis", "machine-status", "APH-1",
                     "--status", "maintenance", "--at", "2026-12-24T09:30")
    assert isinstance(moved["machine"], dict) and moved["machine"]["status"] == "maintenance"


def test_machine_command_refusals(db: Path) -> None:
    seeded(db)
    duplicate = cli_json(db, 1, "--actor", ACTOR, *MACHINE)
    assert duplicate["error"] == "duplicate_machine"
    unknown = cli_json(db, 2, "--actor", ACTOR, "apheresis", "machine-add", "--id", "APH-2",
                       "--site", "North Hall", "--procedures", "whole_blood")
    assert unknown["error"] == "unknown_procedure"
    no_actor = cli_json(db, 2, *MACHINE)
    assert no_actor["error"] == "blank_actor"
    missing = cli_json(db, 1, "--actor", ACTOR, "apheresis", "machine-status", "APH-404",
                       "--status", "retired")
    assert missing["error"] == "machine_not_found"


def test_book_appointment_payload(db: Path) -> None:
    seeded(db)
    payload = cli_json(db, 0, "--actor", ACTOR, *BOOK)
    appointment = payload["appointment"]
    assert isinstance(appointment, dict)
    assert appointment["duration_minutes"] == 90
    assert appointment["ends_at"] == "2026-12-25T10:30:00+00:00"
    assert appointment["buffered_until"] == "2026-12-25T11:00:00+00:00"
    assert appointment["status"] == "booked"


def test_book_conflicts_exit_one_unusable_exit_two(db: Path) -> None:
    seeded(db)
    assert run_cli(db, "--actor", ACTOR, *BOOK)[0] == 0
    clash = cli_json(db, 1, "--actor", ACTOR, "apheresis", "book", "--id", "APT-2",
                     "--donor", "D-1", "--machine", "APH-1", "--procedure", "plasma",
                     "--starts-at", "2026-12-25T10:45", "--at", "2026-12-24T09:30")
    assert clash["error"] == "slot_conflict"
    past = cli_json(db, 1, "--actor", ACTOR, "apheresis", "book", "--id", "APT-3",
                    "--donor", "D-1", "--machine", "APH-1", "--procedure", "plasma",
                    "--starts-at", "2026-12-20T09:00", "--at", "2026-12-24T09:30")
    assert past["error"] == "appointment_in_past"
    bad_time = cli_json(db, 2, "--actor", ACTOR, "apheresis", "book", "--id", "APT-4",
                        "--donor", "D-1", "--machine", "APH-1", "--procedure", "plasma",
                        "--starts-at", "next Tuesday", "--at", "2026-12-24T09:30")
    assert bad_time["error"] == "bad_datetime"
    unsupported = cli_json(db, 1, "--actor", ACTOR, "apheresis", "book", "--id", "APT-5",
                           "--donor", "D-1", "--machine", "APH-1",
                           "--procedure", "red_cell_exchange",
                           "--starts-at", "2026-12-26T09:00", "--at", "2026-12-24T09:30")
    assert unsupported["error"] == "procedure_not_supported"


def test_lifecycle_commands(db: Path) -> None:
    seeded(db)
    assert run_cli(db, "--actor", ACTOR, *BOOK)[0] == 0
    early = cli_json(db, 1, "--actor", ACTOR, "apheresis", "check-in", "APT-1",
                     "--at", "2026-12-24T09:30")
    assert early["error"] == "check_in_too_early"
    checked = cli_json(db, 0, "--actor", ACTOR, "apheresis", "check-in", "APT-1",
                       "--at", "2026-12-25T08:45")
    assert isinstance(checked["appointment"], dict)
    assert checked["appointment"]["status"] == "checked_in"
    done = cli_text(db, 0, "--actor", ACTOR, "apheresis", "complete", "APT-1",
                    "--at", "2026-12-25T10:35")
    assert "APT-1" in done and "completed" in done
    again = cli_json(db, 1, "--actor", ACTOR, "apheresis", "cancel", "APT-1",
                     "--at", "2026-12-25T11:00")
    assert again["error"] == "invalid_apheresis_appointment_transition"


def test_cancel_and_no_show_commands(db: Path) -> None:
    seeded(db)
    assert run_cli(db, "--actor", ACTOR, *BOOK)[0] == 0
    late = cli_json(db, 1, "--actor", ACTOR, "apheresis", "cancel", "APT-1",
                    "--at", "2026-12-25T07:00")
    assert late["error"] == "cancellation_window_closed"
    cancelled = cli_json(db, 0, "--actor", ACTOR, "apheresis", "cancel", "APT-1",
                         "--at", "2026-12-24T12:00")
    assert isinstance(cancelled["appointment"], dict)
    assert cancelled["appointment"]["status"] == "cancelled"
    assert run_cli(db, "--actor", ACTOR, *BOOK)[0] == 1  # same id stays taken
    rebook = ("apheresis", "book", "--id", "APT-2", "--donor", "D-1", "--machine", "APH-1",
              "--procedure", "platelet", "--starts-at", "2026-12-25T09:00",
              "--at", "2026-12-24T12:00")
    assert run_cli(db, "--actor", ACTOR, *rebook)[0] == 0
    absent = cli_json(db, 0, "--actor", ACTOR, "apheresis", "no-show", "APT-2",
                      "--at", "2026-12-25T09:20")
    assert isinstance(absent["appointment"], dict)
    assert absent["appointment"]["status"] == "no_show"
    missing = cli_json(db, 1, "--actor", ACTOR, "apheresis", "no-show", "APT-404",
                       "--at", "2026-12-25T09:20")
    assert missing["error"] == "appointment_not_found"


def test_schedule_and_utilisation_commands(db: Path) -> None:
    seeded(db)
    assert run_cli(db, "--actor", ACTOR, *BOOK)[0] == 0
    schedule = cli_json(db, 0, "apheresis", "schedule", "--date", "2026-12-25",
                        "--machine", "APH-1")
    assert schedule["count"] == 1 and schedule["date"] == "2026-12-25"
    appointments = schedule["appointments"]
    assert isinstance(appointments, list) and appointments[0]["appointment_id"] == "APT-1"
    empty = cli_text(db, 0, "apheresis", "schedule", "--date", "2026-12-27")
    assert "no apheresis appointments on 2026-12-27" in empty
    use = cli_json(db, 0, "apheresis", "utilisation", "--date", "2026-12-25")
    rows = use["utilisation"]
    assert isinstance(rows, list) and rows[0]["booked_minutes"] == 90
    assert rows[0]["percent"] == 18.8 and rows[0]["available_minutes"] == 480
    text = cli_text(db, 0, "apheresis", "utilisation", "--date", "2026-12-25", "--site",
                    "North Hall", "--available-minutes", "180")
    assert "90/180 minutes\t50.0%" in text
    bad = cli_json(db, 2, "apheresis", "utilisation", "--date", "2026-12-25",
                   "--available-minutes", "0")
    assert bad["error"] == "bad_available_minutes"
    unknown = cli_json(db, 1, "apheresis", "schedule", "--date", "2026-12-25",
                       "--machine", "APH-404")
    assert unknown["error"] == "machine_not_found"
