"""Routes CLI: exact payloads, exit contract, and role checks."""

from pathlib import Path

from conftest import ACTOR, assert_blank_actor, cli_json, cli_text
from test_operator_cli import seed_cli_registry

AT = ("--at", "2026-12-24T09:30")
POINTS = ("--point", "A:8000:2000:1:0:480:0", "--point", "B:1000:3000:1:0:480:0",
          "--point", "C:5000:1000:1:0:480:0", "--point", "D:8000:1000:1:0:480:0",
          "--point", "E:0:3000:1:0:480:0", "--point", "F:7000:8000:1:0:480:0")
PLAN = ("routes", "plan", "--id", "R-1", "--vehicle-id", "VAN-1",
        "--capacity-units", "40", "--fixed-cost-minor", "2500",
        "--cost-per-km-minor", "90", *POINTS, *AT)


def test_plan_and_optimise_exact_payloads(db: Path) -> None:
    payload = cli_json(db, 0, "--actor", ACTOR, *PLAN)
    plan = payload["plan"]
    assert isinstance(plan, dict)
    assert plan["sequence"] == ["A", "B", "C", "D", "E", "F"]
    assert plan["total_distance_metres"] == 64000
    assert plan["cost_minor"] == 2500 + 64 * 90
    assert plan["feasible"] is True and plan["reason_codes"] == []
    duration = plan["duration_minutes"]
    assert isinstance(duration, dict) and duration["fraction"] == "128"
    stops = payload["stops"]
    assert isinstance(stops, list) and len(stops) == 6
    assert stops[0]["point_id"] == "A" and stops[0]["leg_distance_metres"] == 10000

    optimised = cli_json(db, 0, "--actor", ACTOR, "routes", "optimise", "R-1",
                         "--id", "R-1-OPT", *AT)
    comparison = optimised["comparison"]
    assert isinstance(comparison, dict)
    assert comparison["nearest_sequence"] == ["E", "B", "C", "D", "A", "F"]
    assert comparison["nearest_distance_metres"] == 36000
    assert comparison["optimised_distance_metres"] == 32000
    assert comparison["two_opt_moves"] == 1
    assert comparison["distance_saved_vs_input_metres"] == 32000
    assert comparison["cost_saved_vs_input_minor"] == 32 * 90
    opt_plan = optimised["plan"]
    assert isinstance(opt_plan, dict)
    assert opt_plan["sequence"] == ["E", "B", "F", "A", "D", "C"]
    assert opt_plan["source_plan_id"] == "R-1"

    summary = cli_json(db, 0, "routes", "summary")["summary"]
    assert isinstance(summary, dict)
    assert (summary["plan_count"], summary["optimised_count"]) == (2, 1)
    assert summary["distance_saved_metres"] == 32000
    assert "saved 32000m" in cli_text(db, 0, "routes", "summary",
                                      "--plan-id", "R-1-OPT")


def test_infeasible_plan_and_summary_exit_1_with_payload(db: Path) -> None:
    payload = cli_json(
        db, 1, "--actor", ACTOR, "routes", "plan", "--id", "R-BAD",
        "--vehicle-id", "VAN-1", "--capacity-units", "10",
        "--cold-chain-leg-minutes", "5",
        "--point", "H-1:4000:0:41:0:7:0", *AT)
    plan = payload["plan"]
    assert isinstance(plan, dict) and plan["feasible"] is False
    assert plan["reason_codes"] == [
        "capacity_exceeded", "demand_exceeds_capacity:H-1", "window_missed:H-1",
        "cold_chain_leg_exceeded:H-1", "cold_chain_leg_exceeded:depot_return"]
    text = cli_text(db, 1, "routes", "summary")
    assert "infeasible_plans R-BAD" in text
    still_bad = cli_json(db, 1, "--actor", ACTOR, "routes", "optimise", "R-BAD",
                         "--id", "R-BAD-OPT", *AT)
    assert still_bad["plan"]["feasible"] is False  # type: ignore[index]


def test_unusable_input_and_actor_contract(db: Path) -> None:
    assert_blank_actor(db, *PLAN)
    bad_spec = cli_json(db, 2, "--actor", ACTOR, "routes", "plan", "--id", "R-1",
                        "--vehicle-id", "VAN-1", "--capacity-units", "40",
                        "--point", "H-1:1000:0", *AT)
    assert bad_spec["error"] == "bad_point_spec"
    bad_number = cli_json(db, 2, "--actor", ACTOR, "routes", "plan", "--id", "R-1",
                          "--vehicle-id", "VAN-1", "--capacity-units", "40",
                          "--point", "H-1:east:0:1:0:60:5", *AT)
    assert bad_number["error"] == "bad_point_spec"
    bad_window = cli_json(db, 2, "--actor", ACTOR, "routes", "plan", "--id", "R-1",
                          "--vehicle-id", "VAN-1", "--capacity-units", "40",
                          "--point", "H-1:1000:0:1:90:30:5", *AT)
    assert bad_window["error"] == "window_inverted"
    cli_json(db, 0, "--actor", ACTOR, *PLAN)
    duplicate = cli_json(db, 1, "--actor", ACTOR, *PLAN)
    assert duplicate["error"] == "duplicate_route_plan"
    unknown = cli_json(db, 1, "--actor", ACTOR, "routes", "optimise", "R-9",
                       "--id", "R-2", *AT)
    assert unknown["error"] == "route_plan_not_found"
    missing = cli_json(db, 1, "routes", "summary", "--plan-id", "R-9")
    assert missing["error"] == "route_plan_not_found"


def test_summary_is_a_read_but_plan_and_optimise_are_role_checked(db: Path) -> None:
    seed_cli_registry(db)
    denied = cli_json(db, 1, "--actor", "auditor-1", *PLAN)
    assert denied["error"] == "permission_denied"
    cli_json(db, 0, "--actor", "auditor-1", "routes", "summary")
    cli_json(db, 0, "--actor", ACTOR, *PLAN)
    denied_opt = cli_json(db, 1, "--actor", "auditor-1", "routes", "optimise",
                          "R-1", "--id", "R-1-OPT", *AT)
    assert denied_opt["error"] == "permission_denied"
    assert "E>B>F>A>D>C" in cli_text(
        db, 0, "--actor", ACTOR, "routes", "optimise", "R-1",
        "--id", "R-1-OPT", *AT)
