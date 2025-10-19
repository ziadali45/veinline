"""Rostering CLI: payloads, exit contract, and role checks."""

from __future__ import annotations

from pathlib import Path

from conftest import ACTOR, assert_blank_actor, cli_json, cli_text
from test_operator_cli import seed_cli_registry

AT = ("--at", "2026-12-24T09:30")
PLAN = ("rostering", "plan", "--id", "ROS-1", "--name", "Bench week",
        "--starts-on", "2026-12-28", "--ends-on", "2027-01-03",
        "--shift", "DAY-1|2026-12-28T07:00|2026-12-28T19:00",
        "--shift", "NIGHT-1|2026-12-28T19:00|2026-12-29T07:00",
        "--require", "DAY-1|COMP-TEST|1", "--require", "NIGHT-1|COMP-TEST|1",
        "--available", "STF-1|2026-12-28T00:00|2026-12-29T00:00",
        "--available", "STF-2|2026-12-28T00:00|2026-12-30T00:00",
        "--assign", "DAY-1|STF-1|COMP-TEST",
        "--assign", "NIGHT-1|STF-2|COMP-TEST", *AT)


def seed_people(db: Path) -> None:
    cli_json(db, 0, "--actor", ACTOR, "competency", "define", "--id", "COMP-TEST",
             "--title", "Bench work", "--area", "testing", "--method",
             "observation", "--validity-months", "12")
    for index in (1, 2):
        cli_json(db, 0, "--actor", ACTOR, "competency", "staff-add", "--id",
                 f"STF-{index}", "--operator", f"tech-{index}", "--name",
                 f"Person {index}")
        cli_json(db, 0, "--actor", ACTOR, "competency", "train", "--id",
                 f"TRN-{index}", "--staff", f"STF-{index}", "--competency",
                 "COMP-TEST", "--on", "2026-12-01", "--trainer", "lead-1")
        cli_json(db, 0, "--actor", ACTOR, "competency", "assess", "--id",
                 f"ASM-{index}", "--staff", f"STF-{index}", "--competency",
                 "COMP-TEST", "--on", "2026-12-02", "--assessor", "lead-1",
                 "--outcome", "competent", "--evidence", "observed bench runs")


def test_plan_check_summary_exact_payloads(db: Path) -> None:
    seed_people(db)
    payload = cli_json(db, 0, "--actor", "planner-1", *PLAN)
    assert payload["feasible"] is True and payload["violations"] == []
    coverage = payload["coverage"]
    assert isinstance(coverage, dict) and coverage["fraction"] == "1"
    fairness = payload["fairness"]
    assert isinstance(fairness, dict)
    assert fairness["variance_minutes"]["fraction"] == "0"  # type: ignore[index]
    assert fairness["mean_night_shifts"]["fraction"] == "1/2"  # type: ignore[index]
    loads = payload["staff_loads"]
    assert isinstance(loads, list) and loads[1]["night_shifts"] == 1
    text = cli_text(db, 0, "rostering", "check", "ROS-1")
    assert "coverage 2/2 (1)" in text and "feasible" in text
    summary = cli_json(db, 0, "rostering", "summary")
    assert summary["count"] == 1 and summary["feasible_count"] == 1
    scoped = cli_json(db, 0, "rostering", "summary", "ROS-1")
    assert scoped["filled_slots"] == 2


def test_infeasible_plan_exits_1_with_violation_payload(db: Path) -> None:
    seed_people(db)
    args = list(PLAN)
    position = args.index("NIGHT-1|STF-2|COMP-TEST")
    del args[position - 1:position + 1]
    payload = cli_json(db, 1, "--actor", "planner-1", *args)
    assert payload["feasible"] is False
    violations = payload["violations"]
    assert isinstance(violations, list)
    assert [item["code"] for item in violations] == ["understaffed"]
    assert payload["coverage"]["fraction"] == "1/2"  # type: ignore[index]
    assert "understaffed" in cli_text(db, 1, "rostering", "check", "ROS-1")
    summary = cli_json(db, 1, "rostering", "summary")
    assert summary["infeasible_count"] == 1


def test_unusable_input_and_actor_contract(db: Path) -> None:
    seed_people(db)
    assert_blank_actor(db, *PLAN)
    args = list(PLAN)
    args[args.index("DAY-1|2026-12-28T07:00|2026-12-28T19:00")] = "DAY-1|2026-12-28T07:00"
    bad_shift = cli_json(db, 2, "--actor", ACTOR, *args)
    assert bad_shift["error"] == "bad_shift_spec"
    args = list(PLAN)
    args[args.index("DAY-1|COMP-TEST|1")] = "DAY-1|COMP-TEST|two"
    bad_count = cli_json(db, 2, "--actor", ACTOR, *args)
    assert bad_count["error"] == "bad_requirement_spec"
    args = list(PLAN)
    args[args.index("STF-1|2026-12-28T00:00|2026-12-29T00:00")] = "STF-1|soon|later"
    bad_window = cli_json(db, 2, "--actor", ACTOR, *args)
    assert bad_window["error"] == "bad_datetime"
    args = list(PLAN)
    args[args.index("DAY-1|STF-1|COMP-TEST")] = "DAY-1|STF-9|COMP-TEST"
    unknown = cli_json(db, 1, "--actor", ACTOR, *args)
    assert unknown["error"] == "staff_not_found"
    cli_json(db, 0, "--actor", ACTOR, *PLAN)
    duplicate = cli_json(db, 1, "--actor", ACTOR, *PLAN)
    assert duplicate["error"] == "duplicate_roster"
    missing = cli_json(db, 1, "rostering", "check", "ROS-9")
    assert missing["error"] == "roster_not_found"
    empty = cli_json(db, 1, "rostering", "summary", "ROS-9")
    assert empty["error"] == "roster_not_found"
    args = list(PLAN)
    args[args.index("DAY-1|STF-1|COMP-TEST")] = "DAY-1|STF-1"
    bad_assign = cli_json(db, 2, "--actor", ACTOR, *args)
    assert bad_assign["error"] == "bad_assignment_spec"


def test_summary_and_check_are_reads_but_plan_is_role_checked(db: Path) -> None:
    seed_cli_registry(db)
    seed_people(db)
    denied = cli_json(db, 1, "--actor", "auditor-1", *PLAN)
    assert denied["error"] == "permission_denied"
    assert cli_json(db, 0, "--actor", "auditor-1", "rostering", "summary")["count"] == 0
    cli_json(db, 0, "--actor", ACTOR, *PLAN)
    cli_json(db, 0, "--actor", "auditor-1", "rostering", "check", "ROS-1")
    assert "ROS-1" in cli_text(db, 0, "rostering", "summary")
