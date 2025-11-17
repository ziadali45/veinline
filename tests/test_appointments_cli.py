"""Appointment CLI: exit codes carry full/ineligible payloads."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from conftest import ACTOR, assert_blank_actor, cli_json, cli_text, register_donor
from veinline.roles import is_mutation

SESSION = ("appointments", "session", "--id", "PLAN-1", "--site", "Cairo centre",
           "--date", "2027-01-11", "--starts-at", "2027-01-11T09:00",
           "--ends-at", "2027-01-11T10:00", "--chairs", "1", "--nurses", "1",
           "--screeners", "4", "--medical-officers", "1", "--slot-minutes", "15",
           "--overbook-percent", "0")


def _book(db: Path, expect: int, appointment_id: str, donor_id: str,
          *extra: str) -> dict[str, Any]:
    payload = cli_json(db, expect, "--actor", ACTOR, "appointments", "book",
                       "--id", appointment_id, "--plan", "PLAN-1",
                       "--donor", donor_id, "--starts-at", "2027-01-11T09:15",
                       "--booked-at", "2027-01-04T09:00", *extra)
    booking: dict[str, Any] = payload["booking"]  # type: ignore[assignment]
    return booking


def test_session_book_full_waitlist_summary_flow(db_with_donor: Path) -> None:
    db = db_with_donor
    assert register_donor(db, "D-2")[0] == 0
    plan = cli_json(db, 0, "--actor", ACTOR, *SESSION)["plan"]
    assert isinstance(plan, dict)
    assert plan["capacity_places"] == 1 and plan["booking_limit_places"] == 1
    assert plan["slot_count"] == 4 and plan["slot_capacity"] == 1
    first = cli_json(db, 0, "--actor", ACTOR, "appointments", "book", "--id", "APT-1",
                     "--plan", "PLAN-1", "--donor", "D-1",
                     "--starts-at", "2027-01-11T09:00",
                     "--booked-at", "2027-01-04T09:00")["booking"]
    assert isinstance(first, dict) and first["outcome"] == "confirmed"
    refused = _book(db, 1, "APT-2", "D-2")
    assert refused["outcome"] == "refused" and refused["appointment"] is None
    assert "session_full" in refused["reason_codes"]
    waiting = _book(db, 1, "APT-2", "D-2", "--waitlist")
    assert waiting["outcome"] == "waitlisted" and waiting["waitlist_position"] == 1
    summary = cli_json(db, 0, "appointments", "summary", "--plan", "PLAN-1",
                       "--at", "2027-01-04T09:00")["summary"]
    assert isinstance(summary, dict)
    assert summary["counts"] == {"booked": 1, "waitlisted": 1}
    assert summary["expected_attendance"]["fraction"] == "67/100"
    assert summary["remaining_places"]["fraction"] == "0"
    waitlist = cli_json(db, 0, "appointments", "waitlist", "--plan", "PLAN-1")
    assert waitlist["count"] == 1
    reminders = cli_json(db, 1, "appointments", "reminders",
                         "--appointment", "APT-1", "--at", "2027-01-04T09:00")
    assert reminders["count"] == 3


def test_cancel_promotes_and_outcome_exits(db_with_donor: Path) -> None:
    db = db_with_donor
    assert register_donor(db, "D-2")[0] == 0
    cli_json(db, 0, "--actor", ACTOR, *SESSION)
    _book(db, 0, "APT-1", "D-1")
    _book(db, 1, "APT-2", "D-2", "--waitlist")
    cancelled = cli_json(db, 0, "--actor", ACTOR, "appointments", "cancel", "APT-1")
    promoted = cancelled["promoted"]
    assert isinstance(promoted, list) and promoted[0]["appointment_id"] == "APT-2"
    outcome = cli_json(db, 1, "--actor", ACTOR, "appointments", "outcome", "APT-2",
                       "--result", "no_show")["appointment"]
    assert isinstance(outcome, dict) and outcome["status"] == "no_show"
    listed = cli_json(db, 0, "appointments", "list", "--status", "no_show")
    assert listed["count"] == 1
    text = cli_text(db, 0, "appointments", "summary", "--plan", "PLAN-1",
                    "--at", "2027-01-04T09:00")
    assert "expected attendance" in text


def test_ineligible_booking_payload_and_exit_1(db: Path) -> None:
    assert register_donor(db, "D-1")[0] == 0
    cli_json(db, 0, "--actor", ACTOR, "donation", "collect", "--id", "DON-1",
             "--donor", "D-1", "--type", "whole_blood", "--volume-ml", "450",
             "--haemoglobin", "140", "--collected-at", "2026-12-20T09:30")
    cli_json(db, 0, "--actor", ACTOR, *SESSION)
    booking = _book(db, 1, "APT-1", "D-1", "--waitlist")
    assert booking["outcome"] == "refused"
    assert booking["reason_codes"] == ["interval_not_met"]
    assert booking["eligibility"]["earliest_on"] == "2027-03-14"


def test_unusable_input_exits_2(db_with_donor: Path) -> None:
    db = db_with_donor
    assert_blank_actor(db, *SESSION)
    cli_json(db, 0, "--actor", ACTOR, *SESSION)
    assert_blank_actor(db, "appointments", "book", "--id", "APT-1", "--plan", "PLAN-1",
                       "--donor", "D-1", "--starts-at", "2027-01-11T09:00")
    bad_kind = cli_json(db, 2, "--actor", ACTOR, "appointments", "book", "--id", "APT-1",
                        "--plan", "PLAN-1", "--donor", "D-1", "--kind", "serum",
                        "--starts-at", "2027-01-11T09:00")
    assert bad_kind["error"] == "unknown_donation_type"
    missing_plan = cli_json(db, 1, "appointments", "summary", "--plan", "PLAN-X")
    assert missing_plan["error"] == "plan_not_found"


def test_read_verbs_are_not_mutations() -> None:
    for verb in ("list", "summary", "waitlist", "reminders"):
        assert not is_mutation([verb], "appointments"), verb
    for verb in ("session", "book", "cancel", "outcome"):
        assert is_mutation([verb], "appointments"), verb
