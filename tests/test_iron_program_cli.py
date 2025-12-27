"""Iron programme CLI: enrol, dispense, summary, exit-code contract."""

from __future__ import annotations

from pathlib import Path

from conftest import ACTOR, assert_blank_actor, cli_json, cli_text, register_donor
from veinline.roles import is_mutation

ENROL = ("--actor", ACTOR, "iron-program", "enrol", "--id", "IP-1", "--donor", "D-1",
         "--ferritin", "25", "--enrolled-on", "2026-10-26",
         "--tablet-cost-minor", "15", "--programme-cost-minor", "2500")
DISPENSE_1 = ("--actor", ACTOR, "iron-program", "dispense", "--id", "DSP-1",
              "--enrolment", "IP-1", "--tablets", "12", "--dispensed-on", "2026-10-26")


def test_enrol_defaults_to_standing_plan_with_exact_schedule(db: Path) -> None:
    register_donor(db)
    payload = cli_json(db, 0, *ENROL)
    enrolment = payload["enrolment"]
    assert isinstance(enrolment, dict)
    assert payload["eligible"] is True
    assert payload["reason_codes"] == ["ferritin_borderline"]
    assert enrolment["preparation"] == "ferrous_sulfate"
    assert enrolment["doses_per_week"] == 3 and enrolment["duration_days"] == 60
    assert enrolment["ends_on"] == "2026-12-24"
    assert enrolment["scheduled_tablets"] == 26
    assert enrolment["planned_cost_minor"] == 2890
    assert enrolment["baseline_ferritin_ng_ml"] == {
        "fraction": "25", "numerator": 25, "denominator": 1, "decimal": "25"}
    schedule = enrolment["dispensing_schedule"]
    assert schedule == [
        {"due_on": "2026-10-26", "tablets": 12, "cumulative_tablets": 12},
        {"due_on": "2026-11-23", "tablets": 12, "cumulative_tablets": 24},
        {"due_on": "2026-12-21", "tablets": 2, "cumulative_tablets": 26}]
    text = cli_text(db, 0, "iron-program", "summary", "IP-1", "--on", "2026-10-26")
    assert "insufficient_data" in text and "cost 2500 minor" in text


def test_non_adherent_dispense_and_summary_exit_1_with_payload(db: Path) -> None:
    register_donor(db)
    cli_json(db, 0, *ENROL)
    first = cli_json(db, 0, *DISPENSE_1)
    summary = first["summary"]
    assert isinstance(summary, dict) and summary["non_adherent"] is False
    # 10 taken of 13 due by the second pack: 10/13, under the 80% line.
    second = cli_json(db, 1, "--actor", ACTOR, "iron-program", "dispense",
                      "--id", "DSP-2", "--enrolment", "IP-1", "--tablets", "12",
                      "--taken", "10", "--dispensed-on", "2026-11-23")
    adherence = second["summary"]["adherence"]  # type: ignore[index]
    assert adherence["fraction"]["fraction"] == "10/13"
    assert adherence["percent"]["fraction"] == "1000/13"
    assert adherence["state"] == "non_adherent" and adherence["adherent"] is False
    assert adherence["tablets_on_hand"] == 14
    one = cli_json(db, 1, "iron-program", "summary", "IP-1", "--on", "2026-11-23")
    assert one["non_adherent"] is True
    assert one["cost_incurred_minor"] == 2500 + 24 * 15
    assert one["next_dispense"] == {"due_on": "2026-12-21", "tablets": 2,
                                    "cumulative_tablets": 26}
    programme = cli_json(db, 1, "iron-program", "summary", "--on", "2026-11-23")
    assert programme["enrolment_count"] == 1
    assert programme["non_adherent_ids"] == ["IP-1"]
    assert programme["total_cost_minor"] == 2860
    assert programme["cost_per_donor_minor"]["fraction"] == "2860"
    text = cli_text(db, 1, "iron-program", "summary", "--on", "2026-11-23")
    assert "1 non-adherent" in text


def test_adherent_course_exits_0(db: Path) -> None:
    register_donor(db)
    cli_json(db, 0, *ENROL)
    cli_json(db, 0, *DISPENSE_1)
    cli_json(db, 0, "--actor", ACTOR, "iron-program", "dispense", "--id", "DSP-2",
             "--enrolment", "IP-1", "--tablets", "12", "--taken", "12",
             "--dispensed-on", "2026-11-23")
    summary = cli_json(db, 0, "iron-program", "summary", "IP-1", "--on", "2026-11-23")
    assert summary["adherence"]["fraction"]["fraction"] == "12/13"  # type: ignore[index]
    assert summary["non_adherent"] is False
    cli_json(db, 0, "iron-program", "summary", "--on", "2026-11-23")


def test_unusable_input_exits_2_and_unknown_enrolment_exits_1(db: Path) -> None:
    register_donor(db)
    assert_blank_actor(db, "iron-program", "enrol", "--id", "IP-1", "--donor", "D-1",
                       "--ferritin", "25", "--tablet-cost-minor", "15",
                       "--programme-cost-minor", "2500")
    ineligible = cli_json(db, 2, "--actor", ACTOR, "iron-program", "enrol", "--id", "IP-1",
                          "--donor", "D-1", "--ferritin", "80",
                          "--tablet-cost-minor", "15", "--programme-cost-minor", "2500")
    assert ineligible["error"] == "iron_program_not_eligible"
    bad = cli_json(db, 2, "--actor", ACTOR, "iron-program", "enrol", "--id", "IP-1",
                   "--donor", "D-1", "--ferritin", "lots",
                   "--tablet-cost-minor", "15", "--programme-cost-minor", "2500")
    assert bad["error"] == "bad_ferritin"
    missing = cli_json(db, 1, "iron-program", "summary", "IP-404")
    assert missing["error"] == "iron_program_enrolment_not_found"


def test_summary_is_a_read_verb_enrol_and_dispense_mutate() -> None:
    assert not is_mutation(["summary"], "iron-program")
    assert is_mutation(["enrol"], "iron-program")
    assert is_mutation(["dispense"], "iron-program")
