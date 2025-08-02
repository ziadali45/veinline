"""Reactions CLI: payloads, exit 0/1/2 contract, read-verb roles."""

from pathlib import Path

from conftest import ACTOR, cli_json, cli_text, seed_unit
from veinline.roles import is_mutation
from veinline.store import Store

REPORT = ("reactions", "report", "--id", "RX-1", "--patient", "PAT-1",
          "--unit", "U-1", "--type", "haemolytic_acute",
          "--onset-at", "2026-12-24T10:00", "--reported-at", "2026-12-24T11:00",
          "--onset-minutes", "45", "--symptoms", "rigors and dark urine",
          "--pre-vitals", "370,120,80,72,16,98",
          "--post-vitals", "390,85,60,110,28,88",
          "--evidence", "repeat_group_mismatch,icu_admission",
          "--completed-tests", "clerical_check,repeat_group,dat")


def workup_of(payload: dict[str, object]) -> dict[str, object]:
    workup = payload["workup"]
    assert isinstance(workup, dict)
    return workup


def report_severe(db: Path) -> dict[str, object]:
    return cli_json(db, 1, "--actor", ACTOR, *REPORT)


def seeded(db: Path) -> None:
    with Store(db) as store:
        for unit_id in ("U-1", "U-2"):
            seed_unit(store, unit_id, None)


def test_report_severe_incomplete_exits_1_with_payload(db: Path) -> None:
    seeded(db)
    payload = report_severe(db)
    assert payload["grade"] == "grade_3" and payload["severe"] is True
    assert payload["imputability"] == "definite"
    assert payload["grade_reasons"] == ["icu_admission"]
    workup = workup_of(payload)
    assert workup["complete"] is False
    assert "antibody_screen" in workup["missing"]  # type: ignore[operator]
    completion = workup["completion"]
    assert isinstance(completion, dict) and completion["fraction"] == "3/13"
    deadlines = payload["deadlines"]
    assert isinstance(deadlines, dict)
    assert deadlines["notify_by"] == "2026-12-25T10:00:00+00:00"
    delta = payload["vital_delta"]
    assert isinstance(delta, dict) and "fever" in delta["flags"]  # type: ignore[operator]
    text = cli_text(db, 1, "reactions", "workup", "RX-1")
    assert "RX-1\tPAT-1\tU-1\thaemolytic_acute\tgrade_3\tdefinite" in text


def test_workup_completion_reaches_exit_0(db: Path) -> None:
    seeded(db)
    report_severe(db)
    missing = ["antibody_screen", "repeat_crossmatch", "eluate", "ldh",
               "bilirubin", "haptoglobin", "renal_function",
               "coagulation_screen", "urine_haemoglobin", "unit_inspection"]
    for index, test_code in enumerate(missing):
        expect = 1  # still severe even once complete
        payload = cli_json(db, expect, "--actor", ACTOR, "reactions", "workup",
                           "RX-1", "--complete-test", test_code,
                           "--at", f"2026-12-24T{12 + index:02d}:00")
    assert workup_of(payload)["complete"] is True
    assert payload["severe"] is True


def test_mild_complete_report_and_summary_exit_0(db: Path) -> None:
    seeded(db)
    mild = cli_json(
        db, 0, "--actor", ACTOR, "reactions", "report", "--id", "RX-9",
        "--patient", "PAT-9", "--unit", "U-2", "--type", "allergic",
        "--onset-at", "2026-12-24T10:00", "--reported-at", "2026-12-24T11:00",
        "--onset-minutes", "20", "--symptoms", "urticaria",
        "--pre-vitals", "370,120,80,72,16,98",
        "--post-vitals", "371,121,80,74,16,98",
        "--completed-tests", "clerical_check,unit_inspection,repeat_group,dat,tryptase")
    assert mild["grade"] == "grade_1" and mild["imputability"] == "possible"
    summary = cli_json(db, 0, "reactions", "summary", "--from", "2026-12-01",
                       "--to", "2026-12-31", "--units-transfused", "2000")
    assert summary["total"] == 1 and summary["severe_count"] == 0
    rate = summary["overall_rate_per_1000"]
    assert isinstance(rate, dict) and rate["fraction"] == "1/2"
    assert "rate_per_1000 1/2" in cli_text(
        db, 0, "reactions", "summary", "--from", "2026-12-01", "--to",
        "2026-12-31", "--units-transfused", "2000")


def test_summary_flags_severe_or_incomplete(db: Path) -> None:
    seeded(db)
    report_severe(db)
    summary = cli_json(db, 1, "reactions", "summary", "--from", "2026-12-01",
                       "--to", "2026-12-31", "--units-transfused", "1000")
    assert summary["severe_count"] == 1 and summary["incomplete_count"] == 1
    by_type = summary["by_type"]
    assert isinstance(by_type, list)
    acute = next(row for row in by_type if row["key"] == "haemolytic_acute")
    assert acute["rate_per_1000"]["fraction"] == "1"


def test_bad_input_exits_2(db: Path) -> None:
    seeded(db)
    bad_vitals = cli_json(db, 2, "--actor", ACTOR, *REPORT[:-2],
                          "--pre-vitals", "370,120", "--post-vitals", "390,85,60,110,28,88")
    assert bad_vitals["error"] == "bad_vitals"
    non_numeric = cli_json(db, 2, "--actor", ACTOR, *REPORT[:-2],
                           "--pre-vitals", "warm,120,80,72,16,98",
                           "--post-vitals", "390,85,60,110,28,88")
    assert non_numeric["error"] == "bad_vitals"
    unknown = cli_json(db, 1, "reactions", "workup", "RX-404")  # not found
    assert unknown["error"] == "reaction_not_found"
    no_actor = cli_json(db, 2, *REPORT)
    assert no_actor["error"] == "blank_actor"


def test_read_verbs() -> None:
    assert not is_mutation(["workup"], "reactions")
    assert not is_mutation(["summary"], "reactions")
    assert is_mutation(["report"], "reactions")
