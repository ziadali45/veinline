"""Neonatal CLI: patient, volume, plan/reserve exit codes, exposure."""

from __future__ import annotations

from pathlib import Path

from conftest import ACTOR, cli_json, cli_text
from neonatal_helpers import add_baby, add_parent
from veinline.roles import is_mutation
from veinline.store import Store

STRICT_FLAGS = ("--irradiated", "--cmv-negative", "--max-age-days", "7", "--aliquots", "4",
                "--at", "2026-12-24T09:30")


def test_patient_add_patients_and_volume(db: Path) -> None:
    created = cli_json(db, 0, "--actor", ACTOR, "neonatal", "patient-add", "--ref", "BABY-1",
                       "--blood-group", "O-", "--date-of-birth", "2026-12-20",
                       "--weight-kg", "2.5", "--at", "2026-12-24T09:30")
    assert created["patient"] == {"patient_ref": "BABY-1", "blood_group": "O-",
                                  "date_of_birth": "2026-12-20", "weight_grams": 2500,
                                  "registered_at": "2026-12-24T09:30:00+00:00",
                                  "registered_by": ACTOR, "notes": ""}
    listed = cli_json(db, 0, "neonatal", "patients")
    assert listed["count"] == 1
    dose = cli_json(db, 0, "neonatal", "volume", "--patient", "BABY-1")
    assert dose["dose_ml"] == 38 and dose["exact_ml"] == {
        "fraction": "75/2", "numerator": 75, "denominator": 2, "decimal": "37.5"}
    exchange = cli_json(db, 0, "neonatal", "volume", "--weight-kg", "2.5", "--exchange")
    assert exchange["exchange_ml"] == 425
    assert "dose 38ml" in cli_text(db, 0, "neonatal", "volume", "--weight-kg", "2.5")
    bad = cli_json(db, 2, "neonatal", "volume", "--weight-kg", "2.5005")
    assert bad["error"] == "bad_weight"
    both = cli_json(db, 2, "neonatal", "volume", "--patient", "BABY-1", "--weight-kg", "2.5")
    assert both["error"] == "volume_weight_required"


def test_plan_reserve_exposure_flow(db: Path) -> None:
    with Store(db) as store:
        add_baby(store)
        add_parent(store, "U-1", donor_id="D-7")
    plan = cli_json(db, 0, "neonatal", "plan", "--patient", "BABY-1", *STRICT_FLAGS)
    assert plan["suitable"] is True and plan["chosen_unit_id"] == "U-1"
    assert plan["volumes_ml"] == [38, 38, 38, 38] and plan["remainder_ml"] == 13
    reserved = cli_json(db, 0, "--actor", ACTOR, "neonatal", "reserve", "--patient", "BABY-1",
                        *STRICT_FLAGS)
    assert reserved["set"]["set_id"] == "NEO-BABY-1-1"  # type: ignore[index]
    assert len(reserved["aliquots"]) == 4  # type: ignore[arg-type]
    # Parent consumed: reserve now exits 1 with the no-suitable payload.
    empty = cli_json(db, 1, "--actor", ACTOR, "neonatal", "reserve", "--patient", "BABY-1",
                     *STRICT_FLAGS)
    assert empty["suitable"] is False and empty["chosen_unit_id"] is None
    assert cli_json(db, 1, "neonatal", "plan", "--patient", "BABY-1",
                    *STRICT_FLAGS)["suitable"] is False
    issued = cli_json(db, 0, "--actor", ACTOR, "neonatal", "aliquot-issue", "NEO-BABY-1-1-A1",
                      "--at", "2026-12-24T11:30")
    assert issued["aliquot"]["status"] == "issued"  # type: ignore[index]
    cli_json(db, 0, "--actor", ACTOR, "neonatal", "aliquot-transfuse", "NEO-BABY-1-1-A1",
             "--at", "2026-12-24T12:30")
    exposure = cli_json(db, 0, "neonatal", "exposure", "--patient", "BABY-1")
    report = exposure["exposure"]
    assert report["distinct_donors"] == 1 and report["exposed_donor_ids"] == ["D-7"]  # type: ignore[index]
    assert "1 donor(s) exposed (D-7)" in cli_text(db, 0, "neonatal", "exposure",
                                                  "--patient", "BABY-1")


def test_cmv_record_and_read_verbs(db: Path) -> None:
    with Store(db) as store:
        add_parent(store, "U-1", cmv_negative=None)
    recorded = cli_json(db, 0, "--actor", ACTOR, "neonatal", "cmv-record", "--unit", "U-1",
                        "--result", "negative", "--at", "2026-12-24T09:30")
    assert recorded["cmv"]["cmv_negative"] is True  # type: ignore[index]
    bad = cli_json(db, 2, "--actor", ACTOR, "neonatal", "cmv-record", "--unit", "U-1",
                   "--result", "unknown")
    assert bad["error"] == "bad_cmv_result"
    for verb in ("patients", "plan", "exposure", "volume"):
        assert not is_mutation([verb], "neonatal"), verb
    for verb in ("patient-add", "reserve", "cmv-record", "aliquot-issue", "aliquot-transfuse"):
        assert is_mutation([verb], "neonatal"), verb
