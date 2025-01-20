"""Persistence for mobile session logistics.

Creating a plan is one transaction that checks the session, the
vehicle, its refrigeration band and box capacity, the session's
expected yield across every active plan, and the vehicle's diary
before writing the plan with its checklist and route stops. Crew
assignment likewise refuses a second claim on the same actor over an
overlapping window. Departure re-reads readiness inside the write,
so the checklist and minimum-crew rules cannot be raced past.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import TypeVar

from veinline.failures import block
from veinline.logistics import (
    ChecklistItem,
    CrewAssignment,
    PlanStatus,
    RouteStop,
    SessionPlan,
    Vehicle,
    VehicleStatus,
    boxes_needed,
    ensure_vehicle_transition,
    normalise_checklist,
    plans_overlap,
    validate_plan,
    validate_route_stops,
    validate_vehicle,
    vehicle_suits_collection,
)
from veinline.records import from_row
from veinline.repository import Repository
from veinline.session_store import SessionStore
from veinline.sessions import CollectionSession, SessionStatus
from veinline.store import Store
from veinline.timeutil import utc_now

_ACTIVE = "status IN ('planned', 'loaded', 'departed')"
RowT = TypeVar("RowT")


@dataclass(frozen=True)
class PlanDetail:
    plan: SessionPlan
    vehicle: Vehicle
    session: CollectionSession
    crew: tuple[CrewAssignment, ...]
    checklist: tuple[ChecklistItem, ...]
    stops: tuple[RouteStop, ...]


class LogisticsStore(Repository):
    """Vehicles and session plans over a shared store."""

    def __init__(self, store: Store) -> None:
        super().__init__(store)
        self._sessions = SessionStore(store)

    # -- vehicles ----------------------------------------------------

    def add_vehicle(self, vehicle: Vehicle, *, actor: str) -> Vehicle:
        with self._write(actor) as registrar:
            checked = validate_vehicle(vehicle)
            self._require_new("vehicles", checked.vehicle_id, "duplicate_vehicle")
            self._insert("vehicles", checked)
            self._audit_event(registrar, "vehicle.add", checked.vehicle_id,
                              f"{checked.capacity_boxes} boxes {checked.capacity_seats} seats "
                              f"{checked.temp_min_celsius}..{checked.temp_max_celsius} C "
                              f"{checked.status.value}")
        return self.get_vehicle(checked.vehicle_id)

    def get_vehicle(self, vehicle_id: str) -> Vehicle:
        return self._get("vehicles", vehicle_id, "vehicle_not_found", Vehicle)

    def list_vehicles(self, status: VehicleStatus | None = None, *, limit: int = 100,
                      offset: int = 0) -> tuple[Vehicle, ...]:
        return self._page("vehicles", {"status": status}, "vehicle_id", Vehicle,
                          limit=limit, offset=offset)

    def transition_vehicle(self, vehicle_id: str, target: VehicleStatus, *, actor: str,
                           at: datetime | None = None) -> Vehicle:
        """Move a vehicle between available, maintenance, and retired.

        A vehicle holding active plans cannot leave ``available``:
        those plans were promised a working cold compartment.
        """
        with self._write(actor, at=at or utc_now()) as changer:
            vehicle = self.get_vehicle(vehicle_id)
            ensure_vehicle_transition(vehicle.status, target)
            if target is not VehicleStatus.AVAILABLE and self._active_plans(
                    "vehicle_id", vehicle_id):
                block(f"vehicle {vehicle_id} holds active plans", "vehicle_has_plans")
            self._update("vehicles", vehicle_id, {"status": target.value})
            self._audit_event(changer, "vehicle.status", vehicle_id,
                              f"{vehicle.status.value}->{target.value}")
        return self.get_vehicle(vehicle_id)

    # -- plans ---------------------------------------------------------

    def create_plan(self, plan: SessionPlan, items: tuple[str, ...],
                    stops: tuple[RouteStop, ...], *, actor: str) -> PlanDetail:
        with self._write(actor) as planner:
            checked = validate_plan(plan)
            if checked.status is not PlanStatus.PLANNED or checked.departed_at is not None:
                block("a new plan starts planned, not departed", "plan_must_start_planned")
            self._require_new("session_plans", checked.plan_id, "duplicate_plan")
            session = self._sessions.get_session(checked.session_id)
            self._check_session_window(checked, session)
            vehicle = self.get_vehicle(checked.vehicle_id)
            self._check_vehicle_for_plan(checked, vehicle)
            self._check_expected_units(checked, session)
            checklist = normalise_checklist(checked.plan_id, items)
            route = validate_route_stops(checked, tuple(
                RouteStop(checked.plan_id, stop.sequence, stop.name, stop.arrives_at)
                for stop in stops))
            self._insert("session_plans", checked)
            for entry in checklist:
                self._insert("plan_checklist", entry)
            for stop in route:
                self._insert("plan_route_stops", stop)
            self._audit_event(planner, "plan.create", checked.plan_id,
                              f"session {checked.session_id} vehicle {checked.vehicle_id} "
                              f"expected {checked.expected_units} units")
        return self.plan_detail(checked.plan_id)

    def _check_session_window(self, plan: SessionPlan, session: CollectionSession) -> None:
        if session.status not in (SessionStatus.PLANNED, SessionStatus.OPEN):
            block(f"session {session.session_id} is {session.status.value}",
                  "session_not_plannable")
        if plan.planned_departure_at > session.starts_at:
            block("planned departure is after the session starts", "plan_window_misses_session")
        if plan.planned_return_at < session.ends_at:
            block("planned return is before the session ends", "plan_window_misses_session")

    def _check_vehicle_for_plan(self, plan: SessionPlan, vehicle: Vehicle) -> None:
        if vehicle.status is not VehicleStatus.AVAILABLE:
            block(f"vehicle {vehicle.vehicle_id} is {vehicle.status.value}",
                  "vehicle_not_available")
        if not vehicle_suits_collection(vehicle):
            block(f"vehicle band {vehicle.temp_min_celsius}..{vehicle.temp_max_celsius} C "
                  "cannot hold whole blood at 2..6 C", "vehicle_band_unsuitable")
        needed = boxes_needed(plan.expected_units)
        if needed > vehicle.capacity_boxes:
            block(f"{plan.expected_units} expected units need {needed} boxes; "
                  f"{vehicle.vehicle_id} carries {vehicle.capacity_boxes}",
                  "vehicle_over_capacity")
        for other in self._active_plans("vehicle_id", vehicle.vehicle_id):
            if plans_overlap(plan, other):
                block(f"vehicle {vehicle.vehicle_id} already serves plan {other.plan_id} then",
                      "vehicle_double_booked")

    def _check_expected_units(self, plan: SessionPlan, session: CollectionSession) -> None:
        promised = self._count(
            f"SELECT COALESCE(SUM(expected_units), 0) FROM session_plans"
            f" WHERE session_id = ? AND {_ACTIVE}", (session.session_id,))
        if promised + plan.expected_units > session.capacity:
            block(f"session {session.session_id} capacity {session.capacity} already "
                  f"promises {promised} units; {plan.expected_units} more exceeds it",
                  "expected_units_exceed_session")

    def _active_plans(self, column: str, value: str) -> tuple[SessionPlan, ...]:
        rows = self._query(
            f"SELECT * FROM session_plans WHERE {column} = ? AND {_ACTIVE}", (value,))
        return tuple(from_row(SessionPlan, row) for row in rows)

    def get_plan(self, plan_id: str) -> SessionPlan:
        return self._get("session_plans", plan_id, "plan_not_found", SessionPlan)

    def plan_detail(self, plan_id: str) -> PlanDetail:
        plan = self.get_plan(plan_id)
        crew = self._rows("plan_crew", plan_id, "role, actor", CrewAssignment)
        checklist = self._rows("plan_checklist", plan_id, "item", ChecklistItem)
        stops = self._rows("plan_route_stops", plan_id, "sequence", RouteStop)
        return PlanDetail(plan, self.get_vehicle(plan.vehicle_id),
                          self._sessions.get_session(plan.session_id), crew, checklist, stops)

    def _rows(self, table: str, plan_id: str, order: str,
              record_type: type[RowT]) -> tuple[RowT, ...]:
        return self._page(table, {"plan_id": plan_id}, order, record_type, limit=1000)

    def list_plans(self, status: PlanStatus | None = None, vehicle_id: str | None = None,
                   session_id: str | None = None, *, limit: int = 100,
                   offset: int = 0) -> tuple[PlanDetail, ...]:
        plans = self._page("session_plans",
                           {"status": status, "vehicle_id": vehicle_id,
                            "session_id": session_id},
                           "planned_departure_at, plan_id", SessionPlan,
                           limit=limit, offset=offset)
        return tuple(self.plan_detail(plan.plan_id) for plan in plans)

