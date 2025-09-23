"""Exchange CLI: exact plan payload, exit 0/1/2 contract, read verbs."""

from __future__ import annotations

from pathlib import Path
from typing import cast

import pytest

from conftest import ACTOR, assert_blank_actor, cli_json, cli_text, run_cli
from veinline.roles import is_mutation

PLAN = ("exchange", "plan", "--id", "RCE-1", "--patient", "SCD-1",
        "--indication", "acute_chest", "--sex", "male", "--height-cm", "175",
        "--weight-kg", "70", "--blood-group", "O+", "--initial-haematocrit", "0.25",
        "--target-haematocrit", "0.30", "--initial-hbs-percent", "85",
        "--planned-on", "2026-12-28", "--at", "2026-12-25T09:30")


def seed_machine(db: Path) -> None:
    code, text = run_cli(db, "--actor", ACTOR, "apheresis", "machine-add", "--id", "APH-1",
                         "--site", "North Hall", "--procedures", "red_cell_exchange")
    assert code == 0, text


def make_plan(db: Path) -> dict[str, object]:
    payload = cli_json(db, 0, "--actor", ACTOR, *PLAN, "--antibody-antigens", "K")
    return cast(dict[str, object], payload["plan"])


def assessment_of(payload: dict[str, object]) -> dict[str, object]:
    return cast(dict[str, object], payload["assessment"])


def summary_of(db: Path, expect: int) -> dict[str, object]:
    return cli_json(db, expect, "exchange", "summary", "--patient", "SCD-1")


def record_session(db: Path, expect: int, post_hbs: str) -> dict[str, object]:
    return cli_json(db, expect, "--actor", ACTOR, "exchange", "session", "--id", "EXS-1",
                    "--plan", "RCE-1", "--machine", "APH-1", "--units-used", "6",
                    "--processed-ml", "4200", "--post-haematocrit", "0.29",
                    "--post-hbs-percent", post_hbs, "--at", "2026-12-28T10:00")


def test_plan_payload_is_exact(db: Path) -> None:
    plan = make_plan(db)
    assert plan["units_required"] == 6
    assert cast(dict[str, object], plan["fraction_remaining"])["fraction"] == "36/85"
    assert cast(dict[str, object], plan["total_blood_volume_ml"])["decimal"] == "4823.754688"
    assert cast(dict[str, object], plan["projected_hbs"])["fraction"] == "3/10"
    requirement = cast(dict[str, object], plan["requirement"])
    assert requirement["sickle_negative"] is True
    assert requirement["phenotype_match_antigens"] == ["C", "c", "E", "e", "K"]
    assert requirement["antibody_negative_antigens"] == ["K"]
    listed_plans = cli_json(db, 0, "exchange", "plans", "--patient", "SCD-1")
    assert listed_plans["count"] == 1
    assert "6 units sickle-negative" in cli_text(db, 0, "exchange", "plans")


@pytest.fixture()
def planned_db(db: Path) -> Path:
    seed_machine(db)
    make_plan(db)
    return db


def test_session_target_met_exits_zero(planned_db: Path) -> None:
    db = planned_db
    payload = record_session(db, 0, "28")
    assessment = assessment_of(payload)
    assert assessment["target_met"] is True and assessment["reason_codes"] == []
    summary = summary_of(db, 0)
    assert summary["latest_target_met"] is True and summary["units_used"] == 6
    assert cast(dict[str, object], summary["gross_iron_infused_mg"])["fraction"] == "29736/25"
    listed_sessions = cli_json(db, 0, "exchange", "sessions", "--plan", "RCE-1")
    assert listed_sessions["count"] == 1


def test_session_target_not_met_exits_one_with_payload(planned_db: Path) -> None:
    db = planned_db
    payload = record_session(db, 1, "35")
    assessment = assessment_of(payload)
    assert assessment["target_met"] is False
    assert assessment["reason_codes"] == ["post_hbs_above_target"]
    summary = summary_of(db, 1)
    assert summary["latest_target_met"] is False
    assert summary["reason_codes"] == ["post_hbs_above_target"]
    text = cli_text(db, 1, "exchange", "summary", "--patient", "SCD-1")
    assert "target not met: post_hbs_above_target" in text


def test_summary_without_session_exits_one(db: Path) -> None:
    make_plan(db)
    summary = summary_of(db, 1)
    assert summary["reason_codes"] == ["no_completed_session"]
    unknown = cli_json(db, 1, "exchange", "summary", "--patient", "SCD-9")
    assert unknown["error"] == "exchange_patient_not_found"


def test_invalid_plan_exits_two(db: Path) -> None:
    argv = [arg if arg != "0.30" else "0.34" for arg in PLAN]
    payload = cli_json(db, 2, "--actor", ACTOR, *argv)
    assert payload["error"] == "target_haematocrit_too_high"
    assert_blank_actor(db, *PLAN)


def test_exchange_read_and_mutation_verbs() -> None:
    assert is_mutation(["plan"], "exchange")
    assert is_mutation(["session"], "exchange")
    assert not is_mutation(["plans"], "exchange")
    assert not is_mutation(["sessions"], "exchange")
    assert not is_mutation(["summary"], "exchange")
    # The same spelling stays a read where it only reports volumes.
    assert not is_mutation(["plan"], "neonatal")


def test_check_unit_suitable_and_not(db: Path) -> None:
    make_plan(db)
    base = ("exchange", "check-unit", "--plan", "RCE-1", "--unit", "U-1",
            "--blood-group", "O-", "--age-days", "6")
    good = cli_json(db, 0, *base, "--sickle-negative", "--leucodepleted",
                    "--negative-antigens", "C,c,E,e,K")
    assert good["suitable"] is True
    assert cast(dict[str, object], good["rbc_ml"])["fraction"] == "168"
    bad = cli_json(db, 1, *base, "--negative-antigens", "C,K")
    assert bad["suitable"] is False
    assert bad["reason_codes"] == ["not_sickle_negative", "not_leucodepleted",
                                   "phenotype_not_matched"]
    assert bad["missing_antigens"] == ["c", "E", "e"]
    assert not is_mutation(["check-unit"], "exchange")


def test_check_unit_patient_negative_antigens(db: Path) -> None:
    make_plan(db)
    payload = cli_json(db, 0, "exchange", "check-unit", "--plan", "RCE-1", "--unit", "U-2",
                       "--blood-group", "O+", "--age-days", "3", "--sickle-negative",
                       "--leucodepleted", "--negative-antigens", "c,E,K",
                       "--patient-negative-antigens", "c,E,K")
    assert payload["suitable"] is True
    assert payload["required_negative_antigens"] == ["c", "E", "K"]


def test_stopped_session_exits_one_and_needs_notes(planned_db: Path) -> None:
    db = planned_db
    stopped = ("exchange", "session", "--id", "EXS-9", "--plan", "RCE-1",
               "--machine", "APH-1", "--units-used", "2", "--processed-ml", "1500",
               "--outcome", "stopped", "--at", "2026-12-28T10:00")
    refused_payload = cli_json(db, 2, "--actor", ACTOR, *stopped)
    assert refused_payload["error"] == "outcome_notes_required"
    payload = cli_json(db, 1, "--actor", ACTOR, *stopped, "--notes", "access lost")
    assert assessment_of(payload)["reason_codes"][0] == "session_stopped"  # type: ignore[index]
