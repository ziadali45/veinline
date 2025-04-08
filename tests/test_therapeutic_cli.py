"""Therapeutic CLI: full course flow and the 0/1/2 exit contract."""

from __future__ import annotations

from pathlib import Path

import pytest

from conftest import cli_json, cli_text, run_cli

ACTOR = ("--actor", "nurse-1")


@pytest.fixture()
def ready(db: Path) -> Path:
    cli_json(db, 0, *ACTOR, "apheresis", "machine-add", "--id", "APH-1",
             "--site", "North Hall", "--procedures", "plasma,red_cell_exchange")
    cli_json(db, 0, *ACTOR, "therapeutic", "patient-add", "--ref", "TP-1",
             "--diagnosis", "neurological", "--weight-kg", "70", "--haematocrit", "0.40",
             "--at", "2026-12-24T09:30")
    cli_json(db, 0, *ACTOR, "therapeutic", "course-add", "--id", "CRS-1", "--patient", "TP-1",
             "--procedure", "plasma_exchange", "--sessions", "5", "--interval-days", "2",
             "--starts-on", "2026-12-28", "--plasma-volumes", "1.5", "--at", "2026-12-24T10:00")
    return db


def test_patient_and_course_payloads(ready: Path) -> None:
    patients = cli_json(ready, 0, "therapeutic", "patients")
    assert patients["count"] == 1
    patient = patients["patients"][0]  # type: ignore[index]
    assert patient["haematocrit"] == "2/5" and patient["weight_grams"] == 70_000
    courses = cli_json(ready, 0, "therapeutic", "courses", "--patient", "TP-1")
    course = courses["courses"][0]  # type: ignore[index]
    assert course["target_ml"] == 4410 and course["replacement_units"] == 9
    assert course["remaining_sessions"] == 5 and course["next_due_on"] == "2026-12-28"
    assert course["planned_dates"][1] == "2026-12-30"  # type: ignore[index]
    text = cli_text(ready, 0, "therapeutic", "courses")
    assert "CRS-1" in text and "0/5 sessions" in text


def test_volume_from_patient_and_bare_inputs(ready: Path) -> None:
    volume = cli_json(ready, 0, "therapeutic", "volume", "--patient", "TP-1",
                      "--procedure", "plasma_exchange", "--plasma-volumes", "1.5")
    assert volume["target_ml"] == 4410
    assert volume["plasma_volume_ml"]["fraction"] == "2940"  # type: ignore[index]
    assert volume["replacement"] == {"kind": "albumin", "units": 9, "unit_ml": 500,
                                      "supplied_ml": 4500, "surplus_ml": 90}
    bare = cli_json(ready, 0, "therapeutic", "volume", "--weight-kg", "70",
                    "--haematocrit", "0.40", "--procedure", "red_cell_exchange",
                    "--fraction-remaining", "0.3")
    assert bare["patient_ref"] is None and bare["target_ml"] == 2360
    assert bare["exact_ml"] is None and bare["decimal_ml"] == "2359.786696"
    assert bare["replacement"]["units"] == 14  # type: ignore[index]
    depletion = cli_text(ready, 0, "therapeutic", "volume", "--patient", "TP-1",
                         "--procedure", "leukodepletion")
    assert "target 9800ml" in depletion and "0 x none" in depletion


def test_session_and_adverse_flow(ready: Path) -> None:
    recorded = cli_json(ready, 0, *ACTOR, "therapeutic", "session-record", "--id", "THS-1",
                        "--course", "CRS-1", "--machine", "APH-1", "--processed-ml", "4410",
                        "--at", "2026-12-28T10:00")
    session = recorded["session"]
    assert session["sequence"] == 1 and session["replacement_units"] == 9  # type: ignore[index]
    assert recorded["remaining_sessions"] == 4 and recorded["next_due_on"] == "2026-12-30"
    adverse = cli_json(ready, 0, *ACTOR, "therapeutic", "adverse-record", "--id", "ADV-1",
                       "--session", "THS-1", "--kind", "citrate_toxicity",
                       "--severity", "moderate", "--action", "calcium gluconate given",
                       "--at", "2026-12-28T11:00")
    assert adverse["adverse_event"]["kind"] == "citrate_toxicity"  # type: ignore[index]
    sessions = cli_json(ready, 0, "therapeutic", "sessions", "--course", "CRS-1")
    assert sessions["count"] == 1
    course = cli_json(ready, 0, "therapeutic", "courses")["courses"][0]  # type: ignore[index]
    assert course["completed_sessions"] == 1 and course["adverse_events"] == 1


def test_exit_one_for_conflicts_and_missing(ready: Path) -> None:
    duplicate = cli_json(ready, 1, *ACTOR, "therapeutic", "patient-add", "--ref", "TP-1",
                         "--diagnosis", "renal", "--weight-kg", "70", "--haematocrit", "0.4")
    assert duplicate["error"] == "duplicate_patient"
    missing = cli_json(ready, 1, "therapeutic", "volume", "--patient", "TP-9",
                       "--procedure", "plasma_exchange")
    assert missing["error"] == "patient_not_found"
    shortfall = cli_json(ready, 1, *ACTOR, "therapeutic", "session-record", "--id", "THS-1",
                         "--course", "CRS-1", "--machine", "APH-1", "--processed-ml", "4410",
                         "--replacement-units", "8", "--at", "2026-12-28T10:00")
    assert shortfall["error"] == "replacement_shortfall"


def test_exit_two_for_unusable_input(ready: Path) -> None:
    for argv, code in [
            (("therapeutic", "patient-add", "--ref", "TP-2", "--diagnosis", "renal",
              "--weight-kg", "70", "--haematocrit", "42"), "haematocrit_out_of_range"),
            (("therapeutic", "volume", "--patient", "TP-1", "--weight-kg", "70",
              "--procedure", "plasma_exchange"), "volume_patient_ambiguous"),
            (("therapeutic", "volume", "--procedure", "plasma_exchange"),
             "volume_patient_required"),
            (("therapeutic", "volume", "--patient", "TP-1", "--procedure", "magic"),
             "unknown_therapeutic_procedure"),
            (("therapeutic", "course-add", "--id", "CRS-2", "--patient", "TP-1",
              "--procedure", "plasma_exchange", "--sessions", "5", "--interval-days", "2",
              "--starts-on", "2026-12-28", "--replacement", "red_cells"),
             "replacement_not_applicable")]:
        payload = cli_json(ready, 2, *ACTOR, *argv)
        assert payload["error"] == code, argv
    code, text = run_cli(ready, "therapeutic", "patients", "--diagnosis", "magic")
    assert code == 2 and "unknown_diagnosis_category" in text
