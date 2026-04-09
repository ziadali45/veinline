"""Capacity CLI: exit codes, exact payloads, role classification."""

from __future__ import annotations

from pathlib import Path

from conftest import ACTOR, assert_blank_actor, cli_json, cli_text
from veinline.roles import is_mutation

PLAN = ("--actor", ACTOR, "capacity", "plan", "--id", "CAP-1",
        "--centre", "Central Donor Centre", "--period-days", "28",
        "--sessions", "20", "--session-minutes", "360", "--chairs", "10",
        "--beds", "4", "--nurses", "8", "--screeners", "3",
        "--medical-officers", "2", "--demand", "2000",
        "--at", "2026-12-26T09:00")


def test_plan_shortfall_exits_1_with_exact_payload(db: Path) -> None:
    payload = cli_json(db, 1, *PLAN)
    plan = payload["plan"]
    assert isinstance(plan, dict)
    assert plan["plan_id"] == "CAP-1"
    inputs = plan["inputs"]
    assert isinstance(inputs, dict)
    assert inputs["yield_fraction"]["fraction"] == "9/10"  # type: ignore[index]
    result = payload["assessment"]
    assert isinstance(result, dict)
    assert result["effective_capacity"] == 1920
    assert result["chair_capacity"] == 1600 and result["bed_capacity"] == 320
    assert result["demand_gap"] == 80 and result["shortfall"] is True
    assert result["coverage"]["fraction"] == "24/25"  # type: ignore[index]
    assert result["shortfall_fraction"]["fraction"] == "1/25"  # type: ignore[index]
    assert result["expected_usable"]["fraction"] == "1728"  # type: ignore[index]
    assert result["stations_per_nurse"]["fraction"] == "7/4"  # type: ignore[index]
    assert result["bottleneck"] == "stations"


def test_plan_covered_exits_0(db: Path) -> None:
    argv = [arg if arg != "2000" else "1800" for arg in PLAN]
    text = cli_text(db, 0, *argv)
    assert "effective 1920/1800 demand" in text
    assert "gap -120" in text and "coverage 16/15" in text


def test_scenario_closes_gap_and_still_short(db: Path) -> None:
    cli_json(db, 1, *PLAN)
    payload = cli_json(db, 0, "--actor", ACTOR, "capacity", "scenario", "CAP-1",
                       "--id", "SCN-1", "--extra-sessions", "1",
                       "--at", "2026-12-26T09:00")
    assert payload["capacity_gain"] == 96
    assert payload["usable_gain"]["fraction"] == "432/5"  # type: ignore[index]
    assert payload["closes_gap"] is True
    assert payload["extra_sessions_needed"] == 1
    assert payload["extended_minutes_needed"] == 45
    short = cli_json(db, 1, "--actor", ACTOR, "capacity", "scenario", "CAP-1",
                     "--id", "SCN-2", "--extra-nurses", "1",
                     "--at", "2026-12-26T09:00")
    assert short["capacity_gain"] == 0 and short["closes_gap"] is False


def test_summary_all_and_one_plan(db: Path) -> None:
    empty = cli_json(db, 0, "capacity", "summary")
    assert empty["count"] == 0 and empty["worst_coverage_plan"] is None
    cli_json(db, 1, *PLAN)
    payload = cli_json(db, 1, "capacity", "summary")
    assert payload["count"] == 1
    assert payload["total_demand"] == 2000
    assert payload["total_effective"] == 1920
    assert payload["total_shortfall"] == 80
    assert payload["shortfall_plans"] == 1
    assert payload["worst_coverage_plan"] == "CAP-1"
    cli_json(db, 0, "--actor", ACTOR, "capacity", "scenario", "CAP-1",
             "--id", "SCN-1", "--extended-minutes", "60",
             "--at", "2026-12-26T09:00")
    one = cli_json(db, 1, "capacity", "summary", "CAP-1")
    assert one["scenario_count"] == 1
    scenarios = one["scenarios"]
    assert isinstance(scenarios, list)
    assert scenarios[0]["capacity_gain"] == 200
    text = cli_text(db, 1, "capacity", "summary")
    assert "shortfall 80 across 1 plan(s)" in text


def test_bad_input_exits_2(db: Path) -> None:
    assert_blank_actor(db, "capacity", "plan", "--id", "CAP-1", "--centre", "C",
                       "--period-days", "28", "--sessions", "20",
                       "--session-minutes", "360", "--chairs", "10", "--beds", "4",
                       "--nurses", "8", "--screeners", "3",
                       "--medical-officers", "2", "--demand", "2000")
    bad_yield = cli_json(db, 2, *PLAN, "--yield", "3/2")
    assert bad_yield["error"] == "implausible_yield_fraction"
    cli_json(db, 1, *PLAN)
    duplicate = cli_json(db, 1, *PLAN)
    assert duplicate["error"] == "duplicate_plan"
    missing = cli_json(db, 1, "capacity", "summary", "CAP-404")
    assert missing["error"] == "plan_not_found"
    empty = cli_json(db, 2, "--actor", ACTOR, "capacity", "scenario", "CAP-1",
                     "--id", "SCN-9")
    assert empty["error"] == "empty_scenario"


def test_capacity_verb_classification() -> None:
    assert is_mutation(["plan"], "capacity")
    assert is_mutation(["scenario"], "capacity")
    assert not is_mutation(["summary"], "capacity")
    # The neonatal plan read is untouched by the capacity mutation.
    assert not is_mutation(["plan"], "neonatal")
