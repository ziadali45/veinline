"""Logistics repository: booking conflicts, crew, kit, lifecycle."""

from __future__ import annotations

from dataclasses import replace
from datetime import date, datetime, timedelta, timezone

import pytest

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
from veinline.logistics import CrewRole, PlanStatus, SessionPlan, VehicleStatus
from veinline.logistics_store import LogisticsStore, PlanDetail
from veinline.session_store import SessionStore
from veinline.sessions import SessionStatus
from veinline.store import Store


def second_session(store: Store, session_id: str = "S-2", *, day: date = date(2026, 12, 20),
                   site: str = "South Hall", capacity: int = 40) -> None:
    session = make_session(session_id, site_name=site, day=day, capacity=capacity)
    SessionStore(store).create_session(session, actor=ACTOR)


@pytest.fixture()
def bare(store: Store) -> LogisticsStore:
    """A logistics store with no session, vehicle, or plan yet."""
    return LogisticsStore(store)


@pytest.fixture()
def logistics(store: Store) -> LogisticsStore:
    """A store already holding session S-1, VAN-1, and PLAN-1."""
    return seed_plan(store)


def attempt(logistics: LogisticsStore, plan: SessionPlan) -> PlanDetail:
    """Create a plan with the standard kit and route for refusal tests."""
    return logistics.create_plan(plan, ITEMS, make_stops(plan.plan_id), actor=ACTOR)


def test_add_list_and_transition_vehicle(store: Store, bare: LogisticsStore) -> None:
    added = bare.add_vehicle(make_vehicle(), actor=ACTOR)
    assert bare.get_vehicle("VAN-1") == added
    assert [v.vehicle_id for v in bare.list_vehicles()] == ["VAN-1"]
    refused("duplicate_vehicle", lambda: bare.add_vehicle(make_vehicle(), actor=ACTOR))
    refused("blank_actor", lambda: bare.add_vehicle(make_vehicle("VAN-2"), actor=" "))
    refused("vehicle_not_found", lambda: bare.get_vehicle("VAN-9"))
    moved = bare.transition_vehicle("VAN-1", VehicleStatus.MAINTENANCE, actor=ACTOR)
    assert moved.status is VehicleStatus.MAINTENANCE
    assert bare.list_vehicles(VehicleStatus.AVAILABLE) == ()
    bare.transition_vehicle("VAN-1", VehicleStatus.RETIRED, actor=ACTOR)
    refused("invalid_vehicle_transition",
            lambda: bare.transition_vehicle("VAN-1", VehicleStatus.AVAILABLE, actor=ACTOR))
    trail = store.audit_trail("vehicle", "VAN-1")
    assert [row["action"] for row in trail] == ["vehicle.add", "vehicle.status", "vehicle.status"]


def test_create_plan_detail_and_audit(store: Store, logistics: LogisticsStore) -> None:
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


def test_create_plan_refusals(store: Store, logistics: LogisticsStore) -> None:
    refused("duplicate_plan", lambda: attempt(logistics, make_plan()))
    refused("plan_must_start_planned",
            lambda: attempt(logistics, make_plan("PLAN-2", status=PlanStatus.LOADED)))
    refused("session_not_found", lambda: attempt(logistics, make_plan("PLAN-2", session_id="S-9")))
    refused("vehicle_not_found",
            lambda: attempt(logistics, make_plan("PLAN-2", vehicle_id="VAN-9")))
    late = make_plan("PLAN-2", planned_departure_at=DEPARTS + timedelta(hours=2))
    refused("plan_window_misses_session", lambda: attempt(logistics, late))
    early = make_plan("PLAN-2", planned_return_at=RETURNS - timedelta(hours=2))
    refused("plan_window_misses_session", lambda: attempt(logistics, early))


def test_create_plan_vehicle_and_capacity_refusals(store: Store, bare: LogisticsStore) -> None:
    SessionStore(store).create_session(make_session(), actor=ACTOR)
    bare.add_vehicle(make_vehicle(status=VehicleStatus.MAINTENANCE), actor=ACTOR)
    refused("vehicle_not_available", lambda: attempt(bare, make_plan()))
    bare.add_vehicle(make_vehicle("VAN-2", temp_max_celsius=10.0), actor=ACTOR)
    refused("vehicle_band_unsuitable", lambda: attempt(bare, make_plan(vehicle_id="VAN-2")))
    bare.add_vehicle(make_vehicle("VAN-3", capacity_boxes=3), actor=ACTOR)
    refused("vehicle_over_capacity", lambda: attempt(bare, make_plan(vehicle_id="VAN-3")))
    bare.add_vehicle(make_vehicle("VAN-4", capacity_boxes=6), actor=ACTOR)
    refused("expected_units_exceed_session",
            lambda: attempt(bare, make_plan(vehicle_id="VAN-4", expected_units=41)))


def test_vehicle_double_booking_and_touching_window(
        store: Store, logistics: LogisticsStore) -> None:
    second_session(store, site="South Hall")
    refused("vehicle_double_booked",
            lambda: attempt(logistics, make_plan("PLAN-2", session_id="S-2", expected_units=5)))
    evening_session = make_session("S-3", site_name="East Hall", start_hour=19, end_hour=20)
    SessionStore(store).create_session(evening_session, actor=ACTOR)
    evening = make_plan("PLAN-3", session_id="S-3", planned_departure_at=RETURNS,
                        planned_return_at=RETURNS + timedelta(hours=2), expected_units=5)
    stops = (replace(make_stops("PLAN-3")[0], arrives_at=RETURNS),
             replace(make_stops("PLAN-3")[1], name="East Hall",
                     arrives_at=RETURNS + timedelta(minutes=30)))
    created = logistics.create_plan(evening, ITEMS, stops, actor=ACTOR)
    assert created.plan.plan_id == "PLAN-3"


def test_expected_units_sum_across_active_plans(store: Store, logistics: LogisticsStore) -> None:
    # The seeded plan promises 35 of the session's 40 places.
    logistics.add_vehicle(make_vehicle("VAN-2"), actor=ACTOR)
    refused("expected_units_exceed_session",
            lambda: attempt(logistics, make_plan("PLAN-2", vehicle_id="VAN-2", expected_units=6)))
    logistics.cancel_plan("PLAN-1", actor=ACTOR, reason="session moved")
    freed = attempt(logistics, make_plan("PLAN-2", vehicle_id="VAN-2", expected_units=40))
    assert freed.plan.expected_units == 40


def test_cancelled_session_cannot_be_planned(store: Store, bare: LogisticsStore) -> None:
    SessionStore(store).create_session(make_session(), actor=ACTOR)
    SessionStore(store).transition_session("S-1", SessionStatus.CANCELLED, actor=ACTOR)
    bare.add_vehicle(make_vehicle(), actor=ACTOR)
    refused("session_not_plannable", lambda: attempt(bare, make_plan()))


def assign(logistics: LogisticsStore, name: str, role: CrewRole,
           plan_id: str = "PLAN-1") -> PlanDetail:
    return logistics.assign_crew(plan_id, name, role, actor=ACTOR)


def crew_up(logistics: LogisticsStore, plan_id: str = "PLAN-1") -> None:
    assign(logistics, "lead-1", CrewRole.LEAD, plan_id)
    assign(logistics, "driver-1", CrewRole.DRIVER, plan_id)


def test_assign_crew_rules(store: Store, logistics: LogisticsStore) -> None:
    detail = assign(logistics, "lead-1", CrewRole.LEAD)
    assert [(m.actor, m.role) for m in detail.crew] == [("lead-1", CrewRole.LEAD)]
    refused("crew_already_assigned", lambda: assign(logistics, "lead-1", CrewRole.DRIVER))
    refused("duplicate_lead", lambda: assign(logistics, "lead-2", CrewRole.LEAD))
    refused("blank_crew_actor", lambda: assign(logistics, " ", CrewRole.DRIVER))
    refused("plan_not_found",
            lambda: logistics.assign_crew("PLAN-9", "x", CrewRole.DRIVER, actor=ACTOR))


def test_crew_double_assignment_and_seats(store: Store, logistics: LogisticsStore) -> None:
    crew_up(logistics)
    second_session(store, site="West Hall")
    logistics.add_vehicle(make_vehicle("VAN-2", capacity_seats=2), actor=ACTOR)
    attempt(logistics, make_plan("PLAN-2", session_id="S-2", vehicle_id="VAN-2", expected_units=5))
    refused("crew_double_assigned",
            lambda: assign(logistics, "driver-1", CrewRole.DRIVER, "PLAN-2"))
    assign(logistics, "lead-9", CrewRole.LEAD, "PLAN-2")
    assign(logistics, "driver-9", CrewRole.DRIVER, "PLAN-2")
    refused("vehicle_seats_full",
            lambda: assign(logistics, "phleb-9", CrewRole.PHLEBOTOMIST, "PLAN-2"))


def load_up(logistics: LogisticsStore, plan_id: str = "PLAN-1") -> None:
    for item in ITEMS:
        logistics.check_item(plan_id, item, actor=ACTOR, at=DEPARTS)


def test_checklist_loading_and_readiness(store: Store, logistics: LogisticsStore) -> None:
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


def test_departure_guards(store: Store, logistics: LogisticsStore) -> None:
    refused("checklist_incomplete", lambda: logistics.depart("PLAN-1", actor=ACTOR))
    load_up(logistics)
    refused("crew_incomplete", lambda: logistics.depart("PLAN-1", actor=ACTOR))
    assign(logistics, "lead-1", CrewRole.LEAD)
    refused("crew_incomplete", lambda: logistics.depart("PLAN-1", actor=ACTOR))
    assign(logistics, "driver-1", CrewRole.DRIVER)
    detail = logistics.depart("PLAN-1", actor=ACTOR, at=DEPARTS)
    assert detail.plan.status is PlanStatus.DEPARTED
    assert detail.plan.departed_at == DEPARTS
    refused("plan_not_assignable", lambda: assign(logistics, "phleb-1", CrewRole.PHLEBOTOMIST))
    refused("invalid_plan_transition", lambda: logistics.depart("PLAN-1", actor=ACTOR))


def test_return_and_cancel_lifecycle(store: Store, logistics: LogisticsStore) -> None:
    refused("cancel_reason_required",
            lambda: logistics.cancel_plan("PLAN-1", actor=ACTOR, reason=" "))
    refused("invalid_plan_transition", lambda: logistics.return_plan("PLAN-1", actor=ACTOR))
    crew_up(logistics)
    load_up(logistics)
    logistics.depart("PLAN-1", actor=ACTOR, at=DEPARTS)
    refused("invalid_plan_transition",
            lambda: logistics.cancel_plan("PLAN-1", actor=ACTOR, reason="called off"))
    refused("return_before_departure", lambda: logistics.return_plan("PLAN-1", actor=ACTOR,
                                          at=DEPARTS - timedelta(minutes=1)))
    detail = logistics.return_plan("PLAN-1", actor=ACTOR, at=RETURNS)
    assert detail.plan.status is PlanStatus.RETURNED
    assert detail.plan.returned_at == RETURNS
    # A returned vehicle and crew are free for the same window again.
    second_session(store, site="Harbour Hall")
    again = attempt(logistics, make_plan("PLAN-2", session_id="S-2", expected_units=5))
    logistics.assign_crew(again.plan.plan_id, "lead-1", CrewRole.LEAD, actor=ACTOR)


def test_cancel_frees_vehicle_and_closes_loading(store: Store, logistics: LogisticsStore) -> None:
    detail = logistics.cancel_plan("PLAN-1", actor=ACTOR, reason="site flooded")
    assert detail.plan.status is PlanStatus.CANCELLED
    refused("plan_not_loading", lambda: logistics.check_item("PLAN-1", ITEMS[0], actor=ACTOR))
    second_session(store, site="Campus Hall")
    created = attempt(logistics, make_plan("PLAN-2", session_id="S-2", expected_units=5))
    assert created.plan.vehicle_id == "VAN-1"
    trail = store.audit_trail("plan", "PLAN-1")
    assert trail[-1]["action"] == "plan.cancelled"
    assert trail[-1]["detail"] == "site flooded"


def test_vehicle_with_active_plan_cannot_leave_available(
        store: Store, logistics: LogisticsStore) -> None:
    refused("vehicle_has_plans",
            lambda: logistics.transition_vehicle("VAN-1", VehicleStatus.MAINTENANCE, actor=ACTOR))
    logistics.cancel_plan("PLAN-1", actor=ACTOR, reason="called off")
    moved = logistics.transition_vehicle("VAN-1", VehicleStatus.MAINTENANCE, actor=ACTOR,
                                         at=datetime(2026, 12, 21, tzinfo=timezone.utc))
    assert moved.status is VehicleStatus.MAINTENANCE


def test_departure_rechecks_vehicle_and_session(store: Store, logistics: LogisticsStore) -> None:
    crew_up(logistics)
    load_up(logistics)
    store.execute("UPDATE vehicles SET status = 'maintenance' WHERE vehicle_id = 'VAN-1'")
    refused("vehicle_not_available", lambda: logistics.depart("PLAN-1", actor=ACTOR))
    store.execute("UPDATE vehicles SET status = 'available' WHERE vehicle_id = 'VAN-1'")
    SessionStore(store).transition_session("S-1", SessionStatus.CANCELLED, actor=ACTOR)
    refused("session_not_plannable", lambda: logistics.depart("PLAN-1", actor=ACTOR))


def test_exact_capacities_and_loaded_crew_additions(
        store: Store, logistics: LogisticsStore) -> None:
    logistics.add_vehicle(make_vehicle("VAN-2", capacity_boxes=1), actor=ACTOR)
    top_up = attempt(logistics, make_plan("PLAN-2", vehicle_id="VAN-2", expected_units=5))
    assert top_up.plan.expected_units == 5  # session promise now exactly 40 of 40
    load_up(logistics)
    assign(logistics, "phleb-1", CrewRole.PHLEBOTOMIST)
    detail = assign(logistics, "phleb-2", CrewRole.PHLEBOTOMIST)
    roles = [member.role for member in detail.crew]
    assert roles.count(CrewRole.PHLEBOTOMIST) == 2
    assert detail.plan.status is PlanStatus.LOADED


def test_return_at_departure_instant_and_item_whitespace(
        store: Store, logistics: LogisticsStore) -> None:
    detail = logistics.check_item("PLAN-1", "  labels  ", actor=ACTOR, at=DEPARTS)
    ticked = next(entry for entry in detail.checklist if entry.item == "labels")
    assert ticked.checked and ticked.checked_by == ACTOR
    crew_up(logistics)
    for item in ("blood bags", "temperature logger"):
        logistics.check_item("PLAN-1", item, actor=ACTOR, at=DEPARTS)
    logistics.depart("PLAN-1", actor=ACTOR, at=DEPARTS)
    returned = logistics.return_plan("PLAN-1", actor=ACTOR, at=DEPARTS)
    assert returned.plan.returned_at == DEPARTS


def test_retired_vehicle_cannot_take_a_plan(store: Store, bare: LogisticsStore) -> None:
    SessionStore(store).create_session(make_session(), actor=ACTOR)
    bare.add_vehicle(make_vehicle(status=VehicleStatus.RETIRED), actor=ACTOR)
    refused("vehicle_not_available", lambda: attempt(bare, make_plan()))
    assert [v.vehicle_id for v in bare.list_vehicles(VehicleStatus.RETIRED)] == ["VAN-1"]
    assert bare.list_vehicles(limit=1, offset=1) == ()
