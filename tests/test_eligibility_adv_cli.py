"""Advanced eligibility CLI: payloads and exit contract."""

from pathlib import Path

import pytest

from conftest import ACTOR, assert_blank_actor, cli_json, cli_text
from test_operator_cli import seed_cli_registry
from veinline.roles import is_mutation


@pytest.fixture(name="db")
def donor_db(db_with_donor: Path) -> Path:
    """This area's CLI tests all assess the registered donor D-1."""
    return db_with_donor


def test_medications_catalogue_read(db: Path) -> None:
    payload = cli_json(db, 0, "eligibility", "medications")
    assert payload["count"] == 20
    filtered = cli_json(db, 0, "eligibility", "medications",
                        "--category", "anticoagulant")
    assert filtered["count"] == 5
    bad = cli_json(db, 2, "eligibility", "medications", "--category", "vitamin")
    assert bad["error"] == "unknown_medication_category"


def test_assess_eligible_exit_0(db: Path) -> None:
    payload = cli_json(db, 0, "--actor", ACTOR, "eligibility", "assess", "D-1",
                       "--id", "EA-1", "--on", "2026-12-24",
                       "--systolic", "120", "--diastolic", "80", "--pulse", "64")
    assert payload["eligible"] is True and payload["decision"] == "eligible"
    assert payload["earliest_eligible_on"] == "2026-12-24"


ASSESS = ("eligibility", "assess", "D-1", "--id", "EA-1", "--on", "2026-12-24")


def test_assess_deferred_payload_exit_1(db: Path) -> None:
    payload = cli_json(
        db, 1, "--actor", ACTOR, *ASSESS,
        "--medication", "isotretinoin:2026-12-01",
        "--travel", "west_africa:2026-12-20:14",
        "--tattoo", "2026-12-01:unlicensed",
        "--piercing", "2026-06-01:licensed",
        "--systolic", "150", "--diastolic", "95", "--pulse", "72",
        "--ira", "new_partner_3m", "--ira", "multiple_partners_3m")
    assert payload["eligible"] is False
    assert payload["decision"] == "deferred_temporary"
    # Tattoo window (2027-03-31) beats travel (2027-03-20) and drug.
    assert payload["earliest_eligible_on"] == "2027-03-31"
    ira = payload["ira"]
    assert isinstance(ira, dict) and ira["score"] == 25
    assert ira["band"] == "enhanced_testing"
    findings = payload["findings"]
    assert isinstance(findings, list)
    assert [f["code"] for f in findings if isinstance(f, dict)] == [
        "medication_isotretinoin", "malaria_travel_west_africa", "tattoo_recent"]
    text = cli_text(db, 1, "--actor", ACTOR, "eligibility", "assess", "D-1",
                    "--id", "EA-2", "--on", "2026-12-24", "--pregnant")
    assert "review_required" in text and "pregnancy_current" in text
    assert "reassess_on\t2027-01-21" in text


def test_summary_exit_codes_and_counts(db: Path) -> None:
    empty = cli_json(db, 0, "eligibility", "summary", "--on", "2026-12-24")
    assert empty["assessments"] == 0 and empty["eligible_fraction"] is None
    cli_json(db, 1, "--actor", ACTOR, *ASSESS,
             "--medication", "dutasteride:still-taking")
    summary = cli_json(db, 1, "eligibility", "summary", "--on", "2026-12-24")
    assert summary["deferred_latest"] == 1 and summary["review_latest"] == 1
    assert summary["category_counts"] == {"medication": 1}
    fraction = summary["eligible_fraction"]
    assert isinstance(fraction, dict) and fraction["fraction"] == "0"
    assert "deferred 1" in cli_text(db, 1, "eligibility", "summary",
                                    "--on", "2026-12-24")


def test_bad_input_exit_2_and_roles(db: Path) -> None:
    assert_blank_actor(db, *ASSESS)
    for extra, code in (
            (("--medication", "caffeine:2026-12-01"), "unknown_medication"),
            (("--medication", "warfarin"), "bad_medication"),
            (("--travel", "atlantis:2026-12-01:7"), "unknown_travel_region"),
            (("--travel", "west_africa:2026-12-01:seven"), "bad_travel"),
            (("--tattoo", "2026-12-01:home"), "bad_body_art"),
            (("--delivered", "2026-12-01:home"), "unknown_delivery_mode"),
            (("--ira", "smoking"), "unknown_ira_answer"),
            (("--ira", "recent_sti_3m"), "incomplete_ira_answer"),
            (("--systolic", "120"), "incomplete_blood_pressure")):
        bad = cli_json(db, 2, "--actor", ACTOR, *ASSESS, *extra)
        assert bad["error"] == code, extra
    unknown = cli_json(db, 1, "--actor", ACTOR, "eligibility", "assess", "D-9",
                       "--id", "EA-9", "--on", "2026-12-24")
    assert unknown["error"] == "donor_not_found"
    assert is_mutation(["assess"], "eligibility")
    assert not is_mutation(["medications"], "eligibility")
    assert not is_mutation(["summary"], "eligibility")
    seed_cli_registry(db)
    denied = cli_json(db, 1, "--actor", "auditor-1", *ASSESS)
    assert denied["error"] == "permission_denied"
    cli_json(db, 0, "--actor", "auditor-1", "eligibility", "medications")


def test_assess_reproductive_and_flag_refusals(db: Path) -> None:
    payload = cli_json(db, 1, "--actor", ACTOR, *ASSESS,
                       "--delivered", "2026-10-01:vaginal", "--weaned", "2026-12-10",
                       "--travel", "south_asia:2026-12-20:14:fever",
                       "--piercing", "2026-12-01:licensed:mucosal")
    assert payload["earliest_eligible_on"] == "2027-12-20"
    ended = cli_json(db, 1, "--actor", ACTOR, "eligibility", "assess", "D-1",
                     "--id", "EA-2", "--on", "2026-12-24",
                     "--pregnancy-ended", "2026-12-01:11")
    assert ended["earliest_eligible_on"] == "2026-12-29"
    for extra in (("--travel", "south_asia:2026-12-01:7:jetlag"),
                  ("--piercing", "2026-12-01:licensed:shiny")):
        bad = cli_json(db, 2, "--actor", ACTOR, *ASSESS, "--id", "EA-3", *extra)
        assert bad["error"] in ("bad_travel", "bad_body_art")
