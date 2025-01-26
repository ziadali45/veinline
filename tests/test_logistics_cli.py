"""Logistics CLI: exact exit codes and payloads for every command."""

from __future__ import annotations

from pathlib import Path

from conftest import ACTOR, cli_json, cli_text, run_cli

SESSION = ("session", "add", "--id", "S-1", "--site", "North Hall", "--date", "2026-12-20",
           "--starts-at", "2026-12-20T09:00", "--ends-at", "2026-12-20T17:00",
           "--capacity", "40", "--lead", "lead-1")
VEHICLE = ("logistics", "vehicle-add", "--id", "VAN-1", "--boxes", "6", "--seats", "8",
           "--temp-min", "2", "--temp-max", "6")
PLAN = ("logistics", "plan-add", "--id", "PLAN-1", "--session", "S-1", "--vehicle", "VAN-1",
        "--departs-at", "2026-12-20T07:30", "--returns-at", "2026-12-20T18:30",
        "--expected-units", "35", "--item", "blood bags", "--item", "labels",
        "--stop", "Depot@2026-12-20T07:30", "--stop", "North Hall@2026-12-20T08:15",
        "--stop", "Depot@2026-12-20T18:30")


def vehicle_db(db: Path) -> Path:
    assert run_cli(db, "--actor", ACTOR, *SESSION)[0] == 0
    assert run_cli(db, "--actor", ACTOR, *VEHICLE)[0] == 0
    return db


def planned_db(db: Path) -> Path:
    vehicle_db(db)
    assert run_cli(db, "--actor", ACTOR, *PLAN)[0] == 0
    return db


def plan_of(payload: dict[str, object]) -> dict[str, object]:
    plan = payload["plan"]
    assert isinstance(plan, dict)
    return plan


def test_vehicle_add_and_list(db: Path) -> None:
    payload = cli_json(db, 0, "--actor", ACTOR, *VEHICLE)
    vehicle = payload["vehicle"]
    assert isinstance(vehicle, dict)
    assert vehicle["status"] == "available" and vehicle["capacity_boxes"] == 6
    assert vehicle["temp_min_celsius"] == 2.0 and vehicle["temp_max_celsius"] == 6.0
    text = cli_text(db, 0, "logistics", "vehicles")
    assert "VAN-1\tavailable\t6 boxes\t8 seats\t2.0..6.0 C" in text
    empty = cli_json(db, 0, "logistics", "vehicles", "--status", "maintenance")
    assert empty == {"count": 0, "vehicles": []}
    duplicate = cli_json(db, 1, "--actor", ACTOR, *VEHICLE)
    assert duplicate["error"] == "duplicate_vehicle"
    bad_status = cli_json(db, 2, "--actor", ACTOR, "logistics", "vehicle-add", "--id", "VAN-2",
                          "--boxes", "2", "--seats", "4", "--temp-min", "2", "--temp-max", "6",
                          "--status", "flying")
    assert bad_status["error"] == "unknown_vehicle_status"
    no_actor = cli_json(db, 2, "logistics", "vehicle-add", "--id", "VAN-2", "--boxes", "2",
                        "--seats", "4", "--temp-min", "2", "--temp-max", "6")
    assert no_actor["error"] == "blank_actor"


def test_plan_add_payload_and_plans_list(db: Path) -> None:
    vehicle_db(db)
    plan = plan_of(cli_json(db, 0, "--actor", ACTOR, *PLAN))
    assert plan["status"] == "planned" and plan["boxes_needed"] == 4
    assert plan["outstanding_items"] == ["blood bags", "labels"]
    assert plan["missing_roles"] == ["lead", "driver"] and plan["ready"] is False
    assert plan["crew"] == []
    stops = plan["stops"]
    assert isinstance(stops, list) and [stop["name"] for stop in stops] == [
        "Depot", "North Hall", "Depot"]
    listed = cli_json(db, 0, "logistics", "plans", "--vehicle", "VAN-1")
    assert listed["count"] == 1
    assert cli_json(db, 0, "logistics", "plans", "--status", "loaded")["count"] == 0
    text = cli_text(db, 0, "logistics", "plans")
    assert "PLAN-1\tplanned\tsession S-1\tvehicle VAN-1\texpected 35" in text


def test_plan_add_refusals_exit_codes(db: Path) -> None:
    planned_db(db)
    clash = cli_json(db, 1, "--actor", ACTOR, "logistics", "plan-add", "--id", "PLAN-2",
                     "--session", "S-1", "--vehicle", "VAN-1",
                     "--departs-at", "2026-12-20T07:30", "--returns-at", "2026-12-20T18:30",
                     "--expected-units", "5", "--item", "bags", "--stop", "Depot@2026-12-20T07:30")
    assert clash["error"] == "vehicle_double_booked"
    bad_stop = cli_json(db, 2, "--actor", ACTOR, "logistics", "plan-add", "--id", "PLAN-3",
                        "--session", "S-1", "--vehicle", "VAN-1",
                        "--departs-at", "2026-12-20T07:30", "--returns-at", "2026-12-20T18:30",
                        "--expected-units", "5", "--item", "bags", "--stop", "Depot 07:30")
    assert bad_stop["error"] == "bad_route_stop"
    unknown = cli_json(db, 1, "--actor", ACTOR, "logistics", "check", "PLAN-404")
    assert unknown["error"] == "plan_not_found"


def test_crew_checklist_check_and_departure(db: Path) -> None:
    planned_db(db)
    blocked = cli_json(db, 1, "logistics", "check", "PLAN-1")
    readiness = blocked["readiness"]
    assert isinstance(readiness, dict)
    assert readiness["ready"] is False
    assert readiness["outstanding_items"] == ["blood bags", "labels"]
    early = cli_json(db, 1, "--actor", ACTOR, "logistics", "depart", "PLAN-1",
                     "--at", "2026-12-20T07:30")
    assert early["error"] == "checklist_incomplete"
    for item in ("blood bags", "labels"):
        plan = plan_of(cli_json(db, 0, "--actor", ACTOR, "logistics", "checklist", "PLAN-1",
                                item, "--at", "2026-12-20T07:00"))
    assert plan["status"] == "loaded" and plan["outstanding_items"] == []
    still_blocked = cli_json(db, 1, "logistics", "check", "PLAN-1")
    verdict = still_blocked["readiness"]
    assert isinstance(verdict, dict) and verdict["missing_roles"] == ["lead", "driver"]
    cli_json(db, 0, "--actor", ACTOR, "logistics", "assign-crew", "PLAN-1", "lead-1",
             "--role", "lead")
    same_person = cli_json(db, 1, "--actor", ACTOR, "logistics", "assign-crew", "PLAN-1",
                           "lead-1", "--role", "driver")
    assert same_person["error"] == "crew_already_assigned"
    bad_role = cli_json(db, 2, "--actor", ACTOR, "logistics", "assign-crew", "PLAN-1",
                        "driver-1", "--role", "navigator")
    assert bad_role["error"] == "unknown_crew_role"
    cli_json(db, 0, "--actor", ACTOR, "logistics", "assign-crew", "PLAN-1", "driver-1",
             "--role", "driver")
    ready = cli_json(db, 0, "logistics", "check", "PLAN-1")
    verdict = ready["readiness"]
    assert isinstance(verdict, dict) and verdict["ready"] is True
    departed = plan_of(cli_json(db, 0, "--actor", ACTOR, "logistics", "depart", "PLAN-1",
                                "--at", "2026-12-20T07:30"))
    assert departed["status"] == "departed"
    assert departed["departed_at"] == "2026-12-20T07:30:00+00:00"
    cancel = cli_json(db, 1, "--actor", ACTOR, "logistics", "cancel", "PLAN-1",
                      "--reason", "called off")
    assert cancel["error"] == "invalid_plan_transition"
    returned = plan_of(cli_json(db, 0, "--actor", ACTOR, "logistics", "return", "PLAN-1",
                                "--at", "2026-12-20T18:30"))
    assert returned["status"] == "returned"
    assert returned["returned_at"] == "2026-12-20T18:30:00+00:00"


def test_cancel_plan_command(db: Path) -> None:
    planned_db(db)
    cancelled = plan_of(cli_json(db, 0, "--actor", ACTOR, "logistics", "cancel", "PLAN-1",
                                 "--reason", "site flooded", "--at", "2026-12-19T12:00"))
    assert cancelled["status"] == "cancelled"
    listed = cli_json(db, 0, "logistics", "plans", "--status", "cancelled")
    assert listed["count"] == 1
    tick = cli_json(db, 1, "--actor", ACTOR, "logistics", "checklist", "PLAN-1", "labels")
    assert tick["error"] == "plan_not_loading"
    missing_item = cli_json(db, 1, "--actor", ACTOR, "logistics", "checklist", "PLAN-1",
                            "generator")
    assert missing_item["error"] == "checklist_item_not_found"


def test_plan_payload_enrichment_and_paging(db: Path) -> None:
    planned_db(db)
    cli_json(db, 0, "--actor", ACTOR, "logistics", "assign-crew", "PLAN-1", "lead-1",
             "--role", "lead")
    cli_json(db, 0, "--actor", ACTOR, "logistics", "assign-crew", "PLAN-1", "phleb-1",
             "--role", "phlebotomist")
    listed = cli_json(db, 0, "logistics", "plans", "--session", "S-1")
    plans = listed["plans"]
    assert isinstance(plans, list) and len(plans) == 1
    plan = plans[0]
    assert isinstance(plan, dict)
    assert plan["crew_by_role"] == {"lead": 1, "phlebotomist": 1}
    assert plan["checked_items"] == 0 and plan["total_items"] == 2
    stops = plan["stops"]
    assert isinstance(stops, list)
    assert [stop["minutes_from_departure"] for stop in stops] == [0, 45, 660]
    page = cli_json(db, 0, "logistics", "vehicles", "--limit", "1", "--offset", "1")
    assert page == {"count": 0, "vehicles": []}
    text = cli_text(db, 1, "logistics", "check", "PLAN-1")
    assert "0/2 items checked" in text and "blood bags" in text
