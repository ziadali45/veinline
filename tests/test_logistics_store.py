"""Logistics repository: booking conflicts, crew, kit, lifecycle."""

from __future__ import annotations

from dataclasses import replace
from datetime import date, datetime, timedelta, timezone

from conftest import ACTOR, refused
from donation_helpers import make_session
from logistics_helpers import (
    DEPARTS,
    ITEMS,
    RETURNS,
    make_plan,
    make_stops,
    make_vehicle,
    seed_plan,
)
from veinline.logistics import CrewRole, PlanStatus, VehicleStatus
from veinline.logistics_store import LogisticsStore
from veinline.session_store import SessionStore
from veinline.sessions import SessionStatus
from veinline.store import Store


def second_session(store: Store, session_id: str = "S-2", *, day: date = date(2026, 12, 20),
                   site: str = "South Hall", capacity: int = 40) -> None:
    SessionStore(store).create_session(
        make_session(session_id, site_name=site, day=day, capacity=capacity), actor=ACTOR)


def test_add_list_and_transition_vehicle(store: Store) -> None:
    logistics = LogisticsStore(store)
    added = logistics.add_vehicle(make_vehicle(), actor=ACTOR)
    assert logistics.get_vehicle("VAN-1") == added
    assert [v.vehicle_id for v in logistics.list_vehicles()] == ["VAN-1"]
    refused("duplicate_vehicle", lambda: logistics.add_vehicle(make_vehicle(), actor=ACTOR))
    refused("blank_actor", lambda: logistics.add_vehicle(make_vehicle("VAN-2"), actor=" "))
    refused("vehicle_not_found", lambda: logistics.get_vehicle("VAN-9"))
    moved = logistics.transition_vehicle("VAN-1", VehicleStatus.MAINTENANCE, actor=ACTOR)
    assert moved.status is VehicleStatus.MAINTENANCE
    assert logistics.list_vehicles(VehicleStatus.AVAILABLE) == ()
    logistics.transition_vehicle("VAN-1", VehicleStatus.RETIRED, actor=ACTOR)
    refused("invalid_vehicle_transition",
            lambda: logistics.transition_vehicle("VAN-1", VehicleStatus.AVAILABLE, actor=ACTOR))
    trail = store.audit_trail("vehicle", "VAN-1")
    assert [row["action"] for row in trail] == ["vehicle.add", "vehicle.status",
                                                "vehicle.status"]


def test_create_plan_detail_and_audit(store: Store) -> None:
    logistics = seed_plan(store)
    detail = logistics.plan_detail("PLAN-1")
    assert detail.plan.status is PlanStatus.PLANNED
    assert detail.vehicle.vehicle_id == "VAN-1" and detail.session.session_id == "S-1"
    assert [entry.item for entry in detail.checklist] == sorted(ITEMS)
    assert [stop.name for stop in detail.stops] == ["Depot", "North Hall", "Depot"]
    assert detail.crew == ()
    assert [d.plan.plan_id for d in logistics.list_plans()] == ["PLAN-1"]
    assert logistics.list_plans(PlanStatus.LOADED) == ()
    refused("bad_page", lambda: logistics.list_plans(limit=0))
    trail = store.audit_trail("plan", "PLAN-1")
    assert [(row["action"], row["actor"]) for row in trail] == [("plan.create", ACTOR)]


def test_create_plan_refusals(store: Store) -> None:
    logistics = seed_plan(store)
    refused("duplicate_plan",
            lambda: logistics.create_plan(make_plan(), ITEMS, make_stops(), actor=ACTOR))
    refused("plan_must_start_planned",
            lambda: logistics.create_plan(make_plan("PLAN-2", status=PlanStatus.LOADED),
                                          ITEMS, make_stops("PLAN-2"), actor=ACTOR))
    refused("session_not_found",
            lambda: logistics.create_plan(make_plan("PLAN-2", session_id="S-9"),
                                          ITEMS, make_stops("PLAN-2"), actor=ACTOR))
    refused("vehicle_not_found",
            lambda: logistics.create_plan(make_plan("PLAN-2", vehicle_id="VAN-9"),
                                          ITEMS, make_stops("PLAN-2"), actor=ACTOR))
    late = make_plan("PLAN-2", planned_departure_at=DEPARTS + timedelta(hours=2))
    refused("plan_window_misses_session",
            lambda: logistics.create_plan(late, ITEMS, make_stops("PLAN-2"), actor=ACTOR))
    early = make_plan("PLAN-2", planned_return_at=RETURNS - timedelta(hours=2))
    refused("plan_window_misses_session",
            lambda: logistics.create_plan(early, ITEMS, make_stops("PLAN-2"), actor=ACTOR))


def test_create_plan_vehicle_and_capacity_refusals(store: Store) -> None:
    SessionStore(store).create_session(make_session(), actor=ACTOR)
    logistics = LogisticsStore(store)
    logistics.add_vehicle(make_vehicle(status=VehicleStatus.MAINTENANCE), actor=ACTOR)
    refused("vehicle_not_available",
            lambda: logistics.create_plan(make_plan(), ITEMS, make_stops(), actor=ACTOR))
    logistics.add_vehicle(make_vehicle("VAN-2", temp_max_celsius=10.0), actor=ACTOR)
    refused("vehicle_band_unsuitable",
            lambda: logistics.create_plan(make_plan(vehicle_id="VAN-2"), ITEMS,
                                          make_stops(), actor=ACTOR))
    logistics.add_vehicle(make_vehicle("VAN-3", capacity_boxes=3), actor=ACTOR)
    refused("vehicle_over_capacity",
            lambda: logistics.create_plan(make_plan(vehicle_id="VAN-3"), ITEMS,
                                          make_stops(), actor=ACTOR))
    logistics.add_vehicle(make_vehicle("VAN-4", capacity_boxes=6), actor=ACTOR)
    refused("expected_units_exceed_session",
            lambda: logistics.create_plan(make_plan(vehicle_id="VAN-4", expected_units=41),
                                          ITEMS, make_stops(), actor=ACTOR))


def test_vehicle_double_booking_and_touching_window(store: Store) -> None:
    logistics = seed_plan(store)
    second_session(store)
    refused("vehicle_double_booked",
            lambda: logistics.create_plan(make_plan("PLAN-2", session_id="S-2",
                                                    expected_units=5),
                                          ITEMS, make_stops("PLAN-2"), actor=ACTOR))
    SessionStore(store).create_session(
        make_session("S-3", site_name="East Hall", start_hour=19, end_hour=20), actor=ACTOR)
    evening = make_plan("PLAN-3", session_id="S-3", planned_departure_at=RETURNS,
                        planned_return_at=RETURNS + timedelta(hours=2), expected_units=5)
    stops = (replace(make_stops("PLAN-3")[0], arrives_at=RETURNS),
             replace(make_stops("PLAN-3")[1], name="East Hall",
                     arrives_at=RETURNS + timedelta(minutes=30)))
    created = logistics.create_plan(evening, ITEMS, stops, actor=ACTOR)
    assert created.plan.plan_id == "PLAN-3"


def test_expected_units_sum_across_active_plans(store: Store) -> None:
    logistics = seed_plan(store)  # 35 of the session's 40 places promised
    logistics.add_vehicle(make_vehicle("VAN-2"), actor=ACTOR)
    refused("expected_units_exceed_session",
            lambda: logistics.create_plan(make_plan("PLAN-2", vehicle_id="VAN-2",
                                                    expected_units=6),
                                          ITEMS, make_stops("PLAN-2"), actor=ACTOR))
    logistics.cancel_plan("PLAN-1", actor=ACTOR, reason="session moved")
    freed = logistics.create_plan(make_plan("PLAN-2", vehicle_id="VAN-2", expected_units=40),
                                  ITEMS, make_stops("PLAN-2"), actor=ACTOR)
    assert freed.plan.expected_units == 40


def test_cancelled_session_cannot_be_planned(store: Store) -> None:
    SessionStore(store).create_session(make_session(), actor=ACTOR)
    SessionStore(store).transition_session("S-1", SessionStatus.CANCELLED, actor=ACTOR)
    logistics = LogisticsStore(store)
    logistics.add_vehicle(make_vehicle(), actor=ACTOR)
    refused("session_not_plannable",
            lambda: logistics.create_plan(make_plan(), ITEMS, make_stops(), actor=ACTOR))


def crew_up(logistics: LogisticsStore, plan_id: str = "PLAN-1") -> None:
    logistics.assign_crew(plan_id, "lead-1", CrewRole.LEAD, actor=ACTOR)
    logistics.assign_crew(plan_id, "driver-1", CrewRole.DRIVER, actor=ACTOR)


def test_assign_crew_rules(store: Store) -> None:
    logistics = seed_plan(store)
    detail = logistics.assign_crew("PLAN-1", "lead-1", CrewRole.LEAD, actor=ACTOR)
    assert [(m.actor, m.role) for m in detail.crew] == [("lead-1", CrewRole.LEAD)]
    refused("crew_already_assigned",
            lambda: logistics.assign_crew("PLAN-1", "lead-1", CrewRole.DRIVER, actor=ACTOR))
    refused("duplicate_lead",
            lambda: logistics.assign_crew("PLAN-1", "lead-2", CrewRole.LEAD, actor=ACTOR))
    refused("blank_crew_actor",
            lambda: logistics.assign_crew("PLAN-1", " ", CrewRole.DRIVER, actor=ACTOR))
    refused("plan_not_found",
            lambda: logistics.assign_crew("PLAN-9", "x", CrewRole.DRIVER, actor=ACTOR))


def test_crew_double_assignment_and_seats(store: Store) -> None:
    logistics = seed_plan(store)
    crew_up(logistics)
    second_session(store)
    logistics.add_vehicle(make_vehicle("VAN-2", capacity_seats=2), actor=ACTOR)
    logistics.create_plan(make_plan("PLAN-2", session_id="S-2", vehicle_id="VAN-2",
                                    expected_units=5),
                          ITEMS, make_stops("PLAN-2"), actor=ACTOR)
    refused("crew_double_assigned",
            lambda: logistics.assign_crew("PLAN-2", "driver-1", CrewRole.DRIVER, actor=ACTOR))
    logistics.assign_crew("PLAN-2", "lead-9", CrewRole.LEAD, actor=ACTOR)
    logistics.assign_crew("PLAN-2", "driver-9", CrewRole.DRIVER, actor=ACTOR)
    refused("vehicle_seats_full",
            lambda: logistics.assign_crew("PLAN-2", "phleb-9", CrewRole.PHLEBOTOMIST,
                                          actor=ACTOR))


def load_up(logistics: LogisticsStore, plan_id: str = "PLAN-1") -> None:
    for item in ITEMS:
        logistics.check_item(plan_id, item, actor=ACTOR, at=DEPARTS)


def test_checklist_loading_and_readiness(store: Store) -> None:
    logistics = seed_plan(store)
    verdict = logistics.readiness("PLAN-1")
    assert not verdict.ready and verdict.missing_roles == ("lead", "driver")
    assert set(verdict.outstanding_items) == set(ITEMS)
    refused("checklist_item_not_found",
            lambda: logistics.check_item("PLAN-1", "generator", actor=ACTOR))
    detail = logistics.check_item("PLAN-1", ITEMS[0], actor=ACTOR, at=DEPARTS)
    checked = next(e for e in detail.checklist if e.item == ITEMS[0])
    assert checked.checked_by == ACTOR and checked.checked_at == DEPARTS
    assert detail.plan.status is PlanStatus.PLANNED
    refused("checklist_item_already_checked",
            lambda: logistics.check_item("PLAN-1", ITEMS[0], actor=ACTOR))
    for item in ITEMS[1:]:
        detail = logistics.check_item("PLAN-1", item, actor=ACTOR, at=DEPARTS)
    assert detail.plan.status is PlanStatus.LOADED
    actions = [row["action"] for row in store.audit_trail("plan", "PLAN-1")]
    assert actions[-2:] == ["plan.check_item", "plan.loaded"]
    crew_up(logistics)
    assert logistics.readiness("PLAN-1").ready


def test_departure_guards(store: Store) -> None:
    logistics = seed_plan(store)
    refused("checklist_incomplete", lambda: logistics.depart("PLAN-1", actor=ACTOR))
    load_up(logistics)
    refused("crew_incomplete", lambda: logistics.depart("PLAN-1", actor=ACTOR))
    logistics.assign_crew("PLAN-1", "lead-1", CrewRole.LEAD, actor=ACTOR)
    refused("crew_incomplete", lambda: logistics.depart("PLAN-1", actor=ACTOR))
    logistics.assign_crew("PLAN-1", "driver-1", CrewRole.DRIVER, actor=ACTOR)
    detail = logistics.depart("PLAN-1", actor=ACTOR, at=DEPARTS)
    assert detail.plan.status is PlanStatus.DEPARTED
    assert detail.plan.departed_at == DEPARTS
    refused("plan_not_assignable",
            lambda: logistics.assign_crew("PLAN-1", "phleb-1", CrewRole.PHLEBOTOMIST,
                                          actor=ACTOR))
    refused("invalid_plan_transition", lambda: logistics.depart("PLAN-1", actor=ACTOR))


def test_return_and_cancel_lifecycle(store: Store) -> None:
    logistics = seed_plan(store)
    refused("cancel_reason_required",
            lambda: logistics.cancel_plan("PLAN-1", actor=ACTOR, reason=" "))
    refused("invalid_plan_transition", lambda: logistics.return_plan("PLAN-1", actor=ACTOR))
    crew_up(logistics)
    load_up(logistics)
    logistics.depart("PLAN-1", actor=ACTOR, at=DEPARTS)
    refused("invalid_plan_transition",
            lambda: logistics.cancel_plan("PLAN-1", actor=ACTOR, reason="called off"))
    refused("return_before_departure",
            lambda: logistics.return_plan("PLAN-1", actor=ACTOR,
                                          at=DEPARTS - timedelta(minutes=1)))
    detail = logistics.return_plan("PLAN-1", actor=ACTOR, at=RETURNS)
    assert detail.plan.status is PlanStatus.RETURNED
    assert detail.plan.returned_at == RETURNS
    # A returned vehicle and crew are free for the same window again.
    second_session(store)
    again = logistics.create_plan(make_plan("PLAN-2", session_id="S-2", expected_units=5),
                                  ITEMS, make_stops("PLAN-2"), actor=ACTOR)
    logistics.assign_crew(again.plan.plan_id, "lead-1", CrewRole.LEAD, actor=ACTOR)


def test_cancel_frees_vehicle_and_closes_loading(store: Store) -> None:
    logistics = seed_plan(store)
    detail = logistics.cancel_plan("PLAN-1", actor=ACTOR, reason="site flooded")
    assert detail.plan.status is PlanStatus.CANCELLED
    refused("plan_not_loading",
            lambda: logistics.check_item("PLAN-1", ITEMS[0], actor=ACTOR))
    second_session(store)
    created = logistics.create_plan(make_plan("PLAN-2", session_id="S-2", expected_units=5),
                                    ITEMS, make_stops("PLAN-2"), actor=ACTOR)
    assert created.plan.vehicle_id == "VAN-1"
    trail = store.audit_trail("plan", "PLAN-1")
    assert trail[-1]["action"] == "plan.cancelled"
    assert trail[-1]["detail"] == "site flooded"


def test_vehicle_with_active_plan_cannot_leave_available(store: Store) -> None:
    logistics = seed_plan(store)
    refused("vehicle_has_plans",
            lambda: logistics.transition_vehicle("VAN-1", VehicleStatus.MAINTENANCE,
                                                 actor=ACTOR))
    logistics.cancel_plan("PLAN-1", actor=ACTOR, reason="called off")
    moved = logistics.transition_vehicle("VAN-1", VehicleStatus.MAINTENANCE, actor=ACTOR,
                                         at=datetime(2026, 12, 21, tzinfo=timezone.utc))
    assert moved.status is VehicleStatus.MAINTENANCE
