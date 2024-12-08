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
