"""Autologous CLI: enrol/bank/standing exits, payloads, role verbs."""

from __future__ import annotations

from pathlib import Path

from conftest import ACTOR, assert_blank_actor, cli_json, cli_text
from veinline.roles import is_mutation

AT = "2026-12-01T09:00"


def enrol(db: Path, expect: int, programme_id: str = "AP-1",
          surgery: str = "2027-01-15", units: str = "3") -> dict[str, object]:
    return cli_json(db, expect, "--actor", ACTOR, "autologous", "enrol",
                    programme_id, "--ref", "PAT-9", "--surgery-on", surgery,
                    "--units", units, "--at", AT)


def bank(db: Path, expect: int, unit_id: str, day: str,
         haemoglobin: str = "128") -> dict[str, object]:
    return cli_json(db, expect, "--actor", ACTOR, "autologous", "bank", unit_id,
                    "--programme", "AP-1", "--donated-on", day,
                    "--haemoglobin", haemoglobin, "--at", AT)


def test_enrol_bank_standing_flow(db: Path) -> None:
    payload = enrol(db, 0)
    schedule = payload["schedule"]
    assert isinstance(schedule, dict)
    assert schedule["feasible"] is True
    assert schedule["latest_start_on"] == "2026-12-29"
    bank(db, 0, "AU-1", "2026-12-29")
    bank(db, 0, "AU-2", "2027-01-05")
    bank(db, 0, "AU-3", "2027-01-12")
    standing = cli_json(db, 0, "autologous", "standing", "AP-1")
    reserve = standing["reserve"]
    assert isinstance(reserve, dict)
    assert (reserve["usable"], reserve["shortfall"]) == (3, 0)
    postponed = cli_json(db, 1, "autologous", "standing", "AP-1",
                         "--surgery-on", "2027-02-20")
    reserve = postponed["reserve"]
    assert isinstance(reserve, dict)
    assert (reserve["usable"], reserve["shortfall"]) == (1, 2)
    assert reserve["reason_codes"] == [
        "units_expire_before_surgery", "reserve_shortfall"]


def test_infeasible_enrolment_exits_one_with_reasons(db: Path) -> None:
    payload = enrol(db, 1, surgery="2026-12-10")
    schedule = payload["schedule"]
    assert isinstance(schedule, dict)
    assert schedule["feasible"] is False
    assert schedule["reason_codes"] == ["insufficient_time_before_surgery"]


def test_bank_refusals_and_transitions(db: Path) -> None:
    enrol(db, 0)
    bank(db, 2, "AU-1", "2026-12-29", haemoglobin="105")
    bank(db, 0, "AU-1", "2026-12-29")
    bank(db, 2, "AU-2", "2027-01-02")
    moved = cli_json(db, 0, "--actor", ACTOR, "autologous", "transfuse", "AU-1",
                     "--on", "2027-01-15", "--at", AT)
    unit = moved["unit"]
    assert isinstance(unit, dict) and unit["status"] == "transfused"
    cli_json(db, 2, "--actor", ACTOR, "autologous", "discard", "AU-1",
             "--on", "2027-01-16", "--at", AT)
    text = cli_text(db, 0, "autologous", "list", "--status", "active")
    assert "AP-1\tPAT-9" in text


def test_role_verbs_and_blank_actor(db: Path) -> None:
    assert is_mutation(["enrol"], "autologous")
    assert is_mutation(["bank"], "autologous")
    assert is_mutation(["transfuse"], "autologous")
    assert not is_mutation(["standing"], "autologous")
    assert not is_mutation(["list"], "autologous")
    assert_blank_actor(db, "autologous", "enrol", "AP-1", "--ref", "PAT-9",
                       "--surgery-on", "2027-01-15", "--units", "3", "--at", AT)
