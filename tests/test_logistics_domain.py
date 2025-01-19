"""Logistics domain rules: vehicles, plans, crew, checklist, route."""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timedelta, timezone

import pytest

from conftest import refused
from veinline.logistics import (
    ChecklistItem,
    CrewAssignment,
    CrewRole,
    PlanStatus,
    RouteStop,
    SessionPlan,
    Vehicle,
    VehicleStatus,
    assess_readiness,
    boxes_needed,
    ensure_plan_transition,
    ensure_vehicle_transition,
    missing_crew_roles,
    normalise_checklist,
    outstanding_items,
    plans_overlap,
    validate_plan,
    validate_route_stops,
    validate_vehicle,
    vehicle_suits_collection,
)

DEPARTS = datetime(2026, 12, 20, 7, 30, tzinfo=timezone.utc)
RETURNS = datetime(2026, 12, 20, 18, 30, tzinfo=timezone.utc)
VAN = Vehicle("VAN-1", 6, 8, 2.0, 6.0)
PLAN = SessionPlan("PLAN-1", "S-1", "VAN-1", DEPARTS, RETURNS, 35)


def test_vehicle_validation_normalises_and_bounds() -> None:
    assert validate_vehicle(replace(VAN, vehicle_id=" VAN-1 ", notes=" fridge ")) == replace(
        VAN, notes="fridge")
    refused("invalid_vehicle_id", lambda: validate_vehicle(replace(VAN, vehicle_id="van 1")))
    refused("capacity_boxes_out_of_range",
            lambda: validate_vehicle(replace(VAN, capacity_boxes=0)))
    refused("capacity_seats_out_of_range",
            lambda: validate_vehicle(replace(VAN, capacity_seats=1)))
    refused("band_inverted", lambda: validate_vehicle(replace(VAN, temp_min_celsius=6.0)))
    refused("band_not_numeric",
            lambda: validate_vehicle(replace(VAN, temp_max_celsius=float("nan"))))
    refused("band_outside_envelope",
            lambda: validate_vehicle(replace(VAN, temp_max_celsius=30.0)))


def test_vehicle_band_must_suit_whole_blood_for_collection() -> None:
    assert vehicle_suits_collection(VAN)
    assert vehicle_suits_collection(replace(VAN, temp_min_celsius=3.0, temp_max_celsius=5.0))
    assert not vehicle_suits_collection(replace(VAN, temp_max_celsius=8.0))
    freezer = replace(VAN, temp_min_celsius=-30.0, temp_max_celsius=-25.0)
    assert not vehicle_suits_collection(freezer)


def test_plan_validation_window_and_expected_units() -> None:
    assert validate_plan(replace(PLAN, notes="  ")) == PLAN
    refused("end_not_after_start",
            lambda: validate_plan(replace(PLAN, planned_return_at=DEPARTS)))
    refused("naive_datetime",
            lambda: validate_plan(replace(PLAN, planned_departure_at=datetime(2026, 12, 20, 7))))
    refused("expected_units_out_of_range",
            lambda: validate_plan(replace(PLAN, expected_units=0)))
    refused("invalid_session_id", lambda: validate_plan(replace(PLAN, session_id="s 1")))


@pytest.mark.parametrize(("current", "target"), [
    (PlanStatus.PLANNED, PlanStatus.LOADED), (PlanStatus.PLANNED, PlanStatus.CANCELLED),
    (PlanStatus.LOADED, PlanStatus.DEPARTED), (PlanStatus.DEPARTED, PlanStatus.RETURNED),
])
def test_plan_transitions_allowed(current: PlanStatus, target: PlanStatus) -> None:
    ensure_plan_transition(current, target)


@pytest.mark.parametrize(("current", "target"), [
    (PlanStatus.PLANNED, PlanStatus.DEPARTED), (PlanStatus.DEPARTED, PlanStatus.CANCELLED),
    (PlanStatus.RETURNED, PlanStatus.PLANNED), (PlanStatus.CANCELLED, PlanStatus.LOADED),
    (PlanStatus.LOADED, PlanStatus.LOADED),
])
def test_plan_transitions_refused(current: PlanStatus, target: PlanStatus) -> None:
    refused("invalid_plan_transition", lambda: ensure_plan_transition(current, target))


def test_vehicle_transitions_and_terminal_retired() -> None:
    ensure_vehicle_transition(VehicleStatus.AVAILABLE, VehicleStatus.MAINTENANCE)
    ensure_vehicle_transition(VehicleStatus.MAINTENANCE, VehicleStatus.AVAILABLE)
    refused("invalid_vehicle_transition",
            lambda: ensure_vehicle_transition(VehicleStatus.RETIRED, VehicleStatus.AVAILABLE))
    assert PlanStatus.DEPARTED.holds_resources
    assert not PlanStatus.RETURNED.holds_resources


def test_overlap_touching_windows_do_not_clash() -> None:
    later = replace(PLAN, plan_id="PLAN-2", planned_departure_at=RETURNS,
                    planned_return_at=RETURNS + timedelta(hours=2))
    inside = replace(later, planned_departure_at=RETURNS - timedelta(minutes=1))
    assert not plans_overlap(PLAN, later)
    assert plans_overlap(PLAN, inside)


@pytest.mark.parametrize(("units", "boxes"), [(1, 1), (10, 1), (11, 2), (35, 4), (60, 6)])
def test_boxes_needed_rounds_up(units: int, boxes: int) -> None:
    assert boxes_needed(units) == boxes


def test_checklist_normalisation_and_outstanding() -> None:
    items = normalise_checklist("PLAN-1", (" bags ", "labels"))
    assert [entry.item for entry in items] == ["bags", "labels"]
    refused("no_checklist_items", lambda: normalise_checklist("PLAN-1", ()))
    refused("blank_checklist_item", lambda: normalise_checklist("PLAN-1", (" ",)))
    refused("duplicate_checklist_item",
            lambda: normalise_checklist("PLAN-1", ("Bags", "bags")))
    done = replace(items[0], checked_by="nurse-1", checked_at=DEPARTS)
    assert outstanding_items((done, items[1])) == ("labels",)


def test_route_stops_sequence_window_and_order() -> None:
    stops = (RouteStop("PLAN-1", 1, " Depot ", DEPARTS),
             RouteStop("PLAN-1", 2, "North Hall", DEPARTS + timedelta(minutes=45)))
    assert [stop.name for stop in validate_route_stops(PLAN, stops)] == ["Depot", "North Hall"]
    refused("no_route_stops", lambda: validate_route_stops(PLAN, ()))
    refused("route_stop_sequence",
            lambda: validate_route_stops(PLAN, (replace(stops[0], sequence=2),)))
    refused("route_stop_outside_window",
            lambda: validate_route_stops(PLAN, (replace(stops[0], arrives_at=RETURNS
                                                        + timedelta(minutes=1)),)))
    refused("route_stop_times_not_ordered",
            lambda: validate_route_stops(PLAN, (stops[0], replace(stops[1],
                                                                  arrives_at=DEPARTS))))


def crew(*roles: CrewRole) -> tuple[CrewAssignment, ...]:
    return tuple(CrewAssignment("PLAN-1", f"crew-{index}", role)
                 for index, role in enumerate(roles))


def test_minimum_crew_is_lead_plus_driver() -> None:
    assert missing_crew_roles(()) == ("lead", "driver")
    assert missing_crew_roles(crew(CrewRole.LEAD, CrewRole.PHLEBOTOMIST)) == ("driver",)
    assert missing_crew_roles(crew(CrewRole.DRIVER, CrewRole.LEAD)) == ()


def test_readiness_needs_loaded_crew_kit_and_vehicle() -> None:
    checked = (ChecklistItem("PLAN-1", "bags", "nurse-1", DEPARTS),)
    full_crew = crew(CrewRole.LEAD, CrewRole.DRIVER)
    loaded = replace(PLAN, status=PlanStatus.LOADED)
    verdict = assess_readiness(loaded, VAN, full_crew, checked)
    assert verdict.ready and verdict.boxes_needed == 4 and verdict.crew_size == 2
    assert not assess_readiness(PLAN, VAN, full_crew, checked).ready
    unchecked = (ChecklistItem("PLAN-1", "bags"),)
    blocked = assess_readiness(loaded, VAN, crew(CrewRole.LEAD), unchecked)
    assert blocked.outstanding_items == ("bags",) and blocked.missing_roles == ("driver",)
    in_shop = replace(VAN, status=VehicleStatus.MAINTENANCE)
    assert not assess_readiness(loaded, in_shop, full_crew, checked).ready
    small = replace(VAN, capacity_boxes=3)
    assert not assess_readiness(loaded, small, full_crew, checked).ready
