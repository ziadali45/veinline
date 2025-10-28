"""Donor-safety CLI: exit codes and exact payloads."""

from pathlib import Path
from typing import cast

from conftest import ACTOR, assert_blank_actor, cli_json, cli_text, register_donor
from veinline.roles import is_mutation


def seed_donation(db: Path) -> None:
    cli_json(db, 0, "--actor", ACTOR, "session", "add", "--id", "S-1",
             "--site", "Cairo centre", "--date", "2026-12-20",
             "--starts-at", "2026-12-20T09:00", "--ends-at", "2026-12-20T17:00",
             "--capacity", "40", "--lead", ACTOR)
    cli_json(db, 0, "--actor", ACTOR, "session", "open", "S-1")
    cli_json(db, 0, "--actor", ACTOR, "donation", "collect", "--id", "DON-1",
             "--donor", "D-1", "--type", "whole_blood", "--volume-ml", "450",
             "--haemoglobin", "140", "--collected-at", "2026-12-20T09:30",
             "--session", "S-1")


def event_of(payload: dict[str, object]) -> dict[str, object]:
    return cast(dict[str, object], payload["event"])


def report(db: Path, expect: int, *extra: str) -> dict[str, object]:
    return cli_json(db, expect, "--actor", ACTOR, "donor-safety", "report",
                    "--id", "EV-1", "--donor", "D-1", "--donation", "DON-1",
                    "--type", "vasovagal", "--occurred-at", "2026-12-20T09:45",
                    "--reported-at", "2026-12-20T11:00", "--onset-minutes", "5",
                    "--symptoms", "felt faint, sat down",
                    "--evidence", "observed_on_site",
                    "--risk-factor", "young_donor", *extra)


def test_report_mild_derives_snapshot(db_with_donor: Path) -> None:
    seed_donation(db_with_donor)
    payload = report(db_with_donor, 0)
    event = event_of(payload)
    assert event["severity"] == "grade_1"
    assert event["imputability"] == "probable"
    assert event["site_name"] == "Cairo centre"
    assert event["experience"] == "first_time"
    assert event["category"] == "systemic"
    assert event["severe"] is False
    assert event["follow_up_due_at"] == "2026-12-22T09:45:00+00:00"
    text = cli_text(db_with_donor, 0, "donor-safety", "events")
    assert "EV-1" in text and "vasovagal grade_1" in text


def test_report_severe_exits_one_with_payload(db_with_donor: Path) -> None:
    seed_donation(db_with_donor)
    payload = cli_json(
        db_with_donor, 1, "--actor", ACTOR, "donor-safety", "report",
        "--id", "EV-9", "--donor", "D-1", "--donation", "DON-1",
        "--type", "nerve_injury", "--occurred-at", "2026-12-21T09:30",
        "--reported-at", "2026-12-21T12:00", "--onset-minutes", "1440",
        "--symptoms", "shooting pain and numbness",
        "--evidence", "persistent_deficit",
        "--evidence", "nerve_conduction_abnormal",
        "--risk-factor", "needle_repositioning")
    event = event_of(payload)
    assert event["severity"] == "grade_3"
    assert event["imputability"] == "definite"
    assert event["severe"] is True
    listed = cli_json(db_with_donor, 1, "donor-safety", "events",
                      "--type", "nerve_injury")
    assert listed["count"] == 1


def test_followup_outcomes_and_exit_codes(db_with_donor: Path) -> None:
    seed_donation(db_with_donor)
    report(db_with_donor, 0)
    worsened = cli_json(
        db_with_donor, 1, "--actor", ACTOR, "donor-safety", "followup",
        "--id", "FU-1", "--event", "EV-1", "--method", "phone",
        "--outcome", "worsened", "--at", "2026-12-22T10:00",
        "--next-due-at", "2026-12-23T10:00")
    state = cast(dict[str, object], worsened["state"])
    assert state["completed"] is False and state["overdue"] is False
    resolved = cli_json(
        db_with_donor, 0, "--actor", ACTOR, "donor-safety", "followup",
        "--id", "FU-2", "--event", "EV-1", "--method", "phone",
        "--outcome", "resolved", "--at", "2026-12-23T09:00")
    done = cast(dict[str, object], resolved["state"])
    assert done["completed"] is True and done["attempts"] == 2
    again = cli_json(
        db_with_donor, 1, "--actor", ACTOR, "donor-safety", "followup",
        "--id", "FU-3", "--event", "EV-1", "--method", "phone",
        "--outcome", "resolved", "--at", "2026-12-24T09:00")
    assert again["error"] == "follow_up_already_completed"


def test_summary_exact_rates_and_action_exit(db_with_donor: Path) -> None:
    seed_donation(db_with_donor)
    report(db_with_donor, 0)
    payload = cli_json(db_with_donor, 1, "donor-safety", "summary",
                       "--from", "2026-12-01", "--to", "2026-12-31",
                       "--at", "2026-12-30T09:00")
    summary = cast(dict[str, object], payload["summary"])
    assert summary["donations"] == 1
    assert summary["total_events"] == 1
    overall = cast(dict[str, object], summary["overall_rate_per_10000"])
    assert overall["fraction"] == "10000"
    by_type = cast(list[dict[str, object]], summary["by_type"])
    vasovagal = next(cell for cell in by_type if cell["key"] == "vasovagal")
    assert cast(dict[str, object], vasovagal["rate_per_10000"])["fraction"] == "10000"
    assert summary["alert_types"] == ["vasovagal"]
    assert summary["overdue_event_ids"] == ["EV-1"]
    assert summary["needs_action"] is True
    follow_up = cast(dict[str, object], summary["follow_up"])
    assert cast(dict[str, object], follow_up["completion"])["fraction"] == "0"
    trend = cast(dict[str, object], summary["trend"])
    assert trend["verdict"] == "insufficient_data"
    clean = cli_json(db_with_donor, 0, "donor-safety", "summary",
                     "--from", "2026-11-01", "--to", "2026-11-30",
                     "--at", "2026-12-30T09:00")
    quiet = cast(dict[str, object], clean["summary"])
    assert quiet["total_events"] == 0 and quiet["needs_action"] is False
    text = cli_text(db_with_donor, 1, "donor-safety", "summary",
                    "--from", "2026-12-01", "--to", "2026-12-31",
                    "--at", "2026-12-30T09:00")
    assert "1 events (0 severe) over 1 donations" in text


def test_unlinked_report_and_input_errors(db: Path) -> None:
    register_donor(db)
    payload = cli_json(
        db, 0, "--actor", ACTOR, "donor-safety", "report", "--id", "EV-1",
        "--donor", "D-1", "--type", "haematoma", "--site", "Mobile unit 4",
        "--experience", "repeat", "--occurred-at", "2026-12-20T10:00",
        "--reported-at", "2026-12-20T12:00", "--onset-minutes", "60",
        "--symptoms", "bruise at venepuncture site",
        "--evidence", "observed_on_site")
    event = event_of(payload)
    assert event["site_name"] == "Mobile unit 4"
    missing_experience = cli_json(
        db, 2, "--actor", ACTOR, "donor-safety", "report", "--id", "EV-2",
        "--donor", "D-1", "--type", "haematoma", "--site", "Mobile unit 4",
        "--occurred-at", "2026-12-20T10:00", "--onset-minutes", "60",
        "--symptoms", "bruise")
    assert missing_experience["error"] == "experience_required"
    bad_type = cli_json(
        db, 2, "--actor", ACTOR, "donor-safety", "report", "--id", "EV-3",
        "--donor", "D-1", "--type", "spontaneous_combustion",
        "--site", "Mobile unit 4", "--experience", "repeat",
        "--occurred-at", "2026-12-20T10:00", "--onset-minutes", "60",
        "--symptoms", "bruise")
    assert bad_type["error"] == "unknown_donor_event_type"
    bad_evidence = cli_json(
        db, 2, "--actor", ACTOR, "donor-safety", "report", "--id", "EV-4",
        "--donor", "D-1", "--type", "haematoma", "--site", "Mobile unit 4",
        "--experience", "repeat", "--occurred-at", "2026-12-20T10:00",
        "--onset-minutes", "60", "--symptoms", "bruise",
        "--evidence", "telepathy")
    assert bad_evidence["error"] == "unknown_evidence"
    assert_blank_actor(db, "donor-safety", "report", "--id", "EV-5",
                       "--donor", "D-1", "--type", "haematoma",
                       "--site", "Mobile unit 4", "--experience", "repeat",
                       "--occurred-at", "2026-12-20T10:00",
                       "--onset-minutes", "60", "--symptoms", "bruise")


def test_read_verbs_are_not_mutations() -> None:
    assert not is_mutation(["events"], "donor-safety")
    assert not is_mutation(["summary"], "donor-safety")
    assert is_mutation(["report"], "donor-safety")
    assert is_mutation(["followup"], "donor-safety")
