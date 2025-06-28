"""Logistics domain rules: vehicles, plans, crew, checklist, route."""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timedelta

import pytest

from conftest import refused
from logistics_helpers import DEPARTS, RETURNS
from veinline import logistics as lg

VAN = lg.Vehicle("VAN-1", 6, 8, 2.0, 6.0)
PLAN = lg.SessionPlan("PLAN-1", "S-1", "VAN-1", DEPARTS, RETURNS, 35)


def test_vehicle_validation_normalises_and_bounds() -> None:
    assert lg.validate_vehicle(replace(VAN, vehicle_id=" VAN-1 ", notes=" fridge ")) == replace(
        VAN, notes="fridge")
    refused("invalid_vehicle_id", lambda: lg.validate_vehicle(replace(VAN, vehicle_id="van 1")))
    refused("capacity_boxes_out_of_range",
            lambda: lg.validate_vehicle(replace(VAN, capacity_boxes=0)))
    refused("capacity_seats_out_of_range",
            lambda: lg.validate_vehicle(replace(VAN, capacity_seats=1)))
    refused("band_inverted", lambda: lg.validate_vehicle(replace(VAN, temp_min_celsius=6.0)))
    refused("band_not_numeric",
            lambda: lg.validate_vehicle(replace(VAN, temp_max_celsius=float("nan"))))
    refused("band_outside_envelope",
            lambda: lg.validate_vehicle(replace(VAN, temp_max_celsius=30.0)))


def test_vehicle_band_must_suit_whole_blood_for_collection() -> None:
    assert lg.vehicle_suits_collection(VAN)
    assert lg.vehicle_suits_collection(replace(VAN, temp_min_celsius=3.0, temp_max_celsius=5.0))
    assert not lg.vehicle_suits_collection(replace(VAN, temp_max_celsius=8.0))
    freezer = replace(VAN, temp_min_celsius=-30.0, temp_max_celsius=-25.0)
    assert not lg.vehicle_suits_collection(freezer)


def test_plan_validation_window_and_expected_units() -> None:
    assert lg.validate_plan(replace(PLAN, notes="  ")) == PLAN
    refused("end_not_after_start",
            lambda: lg.validate_plan(replace(PLAN, planned_return_at=DEPARTS)))
    refused("naive_datetime",
            lambda: lg.validate_plan(replace(PLAN, planned_departure_at=datetime(2026, 12, 20, 7))))
    refused("expected_units_out_of_range",
            lambda: lg.validate_plan(replace(PLAN, expected_units=0)))
    refused("invalid_session_id", lambda: lg.validate_plan(replace(PLAN, session_id="s 1")))


@pytest.mark.parametrize(("current", "target"), [
    (lg.PlanStatus.PLANNED, lg.PlanStatus.LOADED), (lg.PlanStatus.PLANNED, lg.PlanStatus.CANCELLED),
    (lg.PlanStatus.LOADED, lg.PlanStatus.DEPARTED),
    (lg.PlanStatus.DEPARTED, lg.PlanStatus.RETURNED), ])
def test_plan_transitions_allowed(current: lg.PlanStatus, target: lg.PlanStatus) -> None:
    lg.ensure_plan_transition(current, target)


@pytest.mark.parametrize(("current", "target"), [
    (lg.PlanStatus.PLANNED, lg.PlanStatus.DEPARTED),
    (lg.PlanStatus.DEPARTED, lg.PlanStatus.CANCELLED),
    (lg.PlanStatus.RETURNED, lg.PlanStatus.PLANNED),
    (lg.PlanStatus.CANCELLED, lg.PlanStatus.LOADED),
    (lg.PlanStatus.LOADED, lg.PlanStatus.LOADED), ])
def test_plan_transitions_refused(current: lg.PlanStatus, target: lg.PlanStatus) -> None:
    refused("invalid_plan_transition", lambda: lg.ensure_plan_transition(current, target))


def test_vehicle_transitions_and_terminal_retired() -> None:
    lg.ensure_vehicle_transition(lg.VehicleStatus.AVAILABLE, lg.VehicleStatus.MAINTENANCE)
    lg.ensure_vehicle_transition(lg.VehicleStatus.MAINTENANCE, lg.VehicleStatus.AVAILABLE)
    refused("invalid_vehicle_transition",
            lambda: lg.ensure_vehicle_transition(
                lg.VehicleStatus.RETIRED, lg.VehicleStatus.AVAILABLE))
    assert lg.PlanStatus.DEPARTED.holds_resources
    assert not lg.PlanStatus.RETURNED.holds_resources


def test_overlap_touching_windows_do_not_clash() -> None:
    later = replace(PLAN, plan_id="PLAN-2", planned_departure_at=RETURNS,
                    planned_return_at=RETURNS + timedelta(hours=2))
    inside = replace(later, planned_departure_at=RETURNS - timedelta(minutes=1))
    assert not lg.plans_overlap(PLAN, later)
    assert lg.plans_overlap(PLAN, inside)


@pytest.mark.parametrize(("units", "boxes"), [(1, 1), (10, 1), (11, 2), (35, 4), (60, 6)])
def test_boxes_needed_rounds_up(units: int, boxes: int) -> None:
    assert lg.boxes_needed(units) == boxes


def test_checklist_normalisation_and_outstanding() -> None:
    items = lg.normalise_checklist("PLAN-1", (" bags ", "labels"))
    assert [entry.item for entry in items] == ["bags", "labels"]
    refused("no_checklist_items", lambda: lg.normalise_checklist("PLAN-1", ()))
    refused("blank_checklist_item", lambda: lg.normalise_checklist("PLAN-1", (" ",)))
    refused("duplicate_checklist_item", lambda: lg.normalise_checklist("PLAN-1", ("Bags", "bags")))
    done = replace(items[0], checked_by="nurse-1", checked_at=DEPARTS)
    assert lg.outstanding_items((done, items[1])) == ("labels",)


def test_route_stops_sequence_window_and_order() -> None:
    stops = (lg.RouteStop("PLAN-1", 1, " Depot ", DEPARTS),
             lg.RouteStop("PLAN-1", 2, "North Hall", DEPARTS + timedelta(minutes=45)))
    assert [stop.name for stop in lg.validate_route_stops(PLAN, stops)] == ["Depot", "North Hall"]
    refused("no_route_stops", lambda: lg.validate_route_stops(PLAN, ()))
    refused("route_stop_sequence",
            lambda: lg.validate_route_stops(PLAN, (replace(stops[0], sequence=2),)))
    refused("route_stop_outside_window",
            lambda: lg.validate_route_stops(PLAN, (replace(stops[0], arrives_at=RETURNS
                                                        + timedelta(minutes=1)),)))
    refused("route_stop_times_not_ordered",
            lambda: lg.validate_route_stops(
                PLAN, (stops[0], replace(stops[1], arrives_at=DEPARTS))))


def crew(*roles: lg.CrewRole) -> tuple[lg.CrewAssignment, ...]:
    return tuple(lg.CrewAssignment("PLAN-1", f"crew-{index}", role)
                 for index, role in enumerate(roles))


def test_minimum_crew_is_lead_plus_driver() -> None:
    assert lg.missing_crew_roles(()) == ("lead", "driver")
    assert lg.missing_crew_roles(crew(lg.CrewRole.LEAD, lg.CrewRole.PHLEBOTOMIST)) == ("driver",)
    assert lg.missing_crew_roles(crew(lg.CrewRole.DRIVER, lg.CrewRole.LEAD)) == ()


def test_readiness_needs_loaded_crew_kit_and_vehicle() -> None:
    checked = (lg.ChecklistItem("PLAN-1", "bags", "nurse-1", DEPARTS),)
    full_crew = crew(lg.CrewRole.LEAD, lg.CrewRole.DRIVER)
    loaded = replace(PLAN, status=lg.PlanStatus.LOADED)
    verdict = lg.assess_readiness(loaded, VAN, full_crew, checked)
    assert verdict.ready and verdict.boxes_needed == 4 and verdict.crew_size == 2
    assert verdict.checked_items == 1 and verdict.total_items == 1
    assert not lg.assess_readiness(PLAN, VAN, full_crew, checked).ready
    unchecked = (lg.ChecklistItem("PLAN-1", "bags"),)
    blocked = lg.assess_readiness(loaded, VAN, crew(lg.CrewRole.LEAD), unchecked)
    assert blocked.outstanding_items == ("bags",) and blocked.missing_roles == ("driver",)
    in_shop = replace(VAN, status=lg.VehicleStatus.MAINTENANCE)
    assert not lg.assess_readiness(loaded, in_shop, full_crew, checked).ready
    small = replace(VAN, capacity_boxes=3)
    assert not lg.assess_readiness(loaded, small, full_crew, checked).ready


def test_readiness_seat_overflow_and_exact_boxes() -> None:
    checked = (lg.ChecklistItem("PLAN-1", "bags", "nurse-1", DEPARTS),)
    loaded = replace(PLAN, status=lg.PlanStatus.LOADED, expected_units=60)
    exact = lg.assess_readiness(loaded, VAN, crew(lg.CrewRole.LEAD, lg.CrewRole.DRIVER), checked)
    assert exact.ready and exact.boxes_needed == VAN.capacity_boxes
    crowded = crew(lg.CrewRole.LEAD, lg.CrewRole.DRIVER, *([lg.CrewRole.PHLEBOTOMIST] * 7))
    verdict = lg.assess_readiness(loaded, VAN, crowded, checked)
    assert not verdict.ready and verdict.crew_size == 9
    assert verdict.capacity_seats == VAN.capacity_seats


def test_boxes_needed_refuses_non_positive_yield() -> None:
    refused("expected_units_out_of_range", lambda: lg.boxes_needed(0))
    refused("expected_units_out_of_range", lambda: lg.boxes_needed(-25))
    assert lg.boxes_needed(61) == 7  # one unit into the seventh box
