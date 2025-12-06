"""Mobile session logistics: vehicles, crew, kit, and route plans.

A plan sends one vehicle and its crew to one collection session. The
planned window covers loading, travel, the session itself, and the
return leg, so vehicle and crew claims are judged on that whole
window rather than the session hours alone. Checking the last
equipment item is what loads the vehicle: ``planned`` becomes
``loaded`` only when nothing on the checklist is outstanding, and
departure additionally needs a lead and a distinct driver aboard.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, replace
from datetime import datetime

from veinline import validation
from veinline.blood import COMPONENT_SPECS, ComponentType
from veinline.failures import reject
from veinline.records import Noted
from veinline.timeutil import require_all_aware, require_ordered

# One transport box carries ten whole-blood units; vehicle box
# capacity is converted through this single figure everywhere.
UNITS_PER_BOX = 10
MAX_VEHICLE_BOXES = 60
MAX_VEHICLE_SEATS = 40
MAX_EXPECTED_UNITS = 500
# Widest refrigeration band any fleet vehicle may declare, spanning
# the freezer and platelet-incubator extremes in COMPONENT_SPECS.
FLEET_BAND_CELSIUS = (-40.0, 24.0)


class VehicleStatus(validation.ParseableEnum):
    AVAILABLE = "available"
    MAINTENANCE = "maintenance"
    RETIRED = "retired"


VEHICLE_TRANSITIONS: dict[VehicleStatus, frozenset[VehicleStatus]] = {
    VehicleStatus.AVAILABLE: frozenset({VehicleStatus.MAINTENANCE, VehicleStatus.RETIRED}),
    VehicleStatus.MAINTENANCE: frozenset({VehicleStatus.AVAILABLE, VehicleStatus.RETIRED}),
    VehicleStatus.RETIRED: frozenset(), }


class CrewRole(validation.ParseableEnum):
    LEAD = "lead"
    DRIVER = "driver"
    PHLEBOTOMIST = "phlebotomist"


class PlanStatus(validation.ParseableEnum):
    PLANNED = "planned"
    LOADED = "loaded"
    DEPARTED = "departed"
    RETURNED = "returned"
    CANCELLED = "cancelled"

    @property
    def holds_resources(self) -> bool:
        """Planned, loaded, and departed plans claim vehicle and crew."""
        return self in (PlanStatus.PLANNED, PlanStatus.LOADED, PlanStatus.DEPARTED)


PLAN_TRANSITIONS: dict[PlanStatus, frozenset[PlanStatus]] = {
    PlanStatus.PLANNED: frozenset({PlanStatus.LOADED, PlanStatus.CANCELLED}),
    PlanStatus.LOADED: frozenset({PlanStatus.DEPARTED, PlanStatus.CANCELLED}),
    PlanStatus.DEPARTED: frozenset({PlanStatus.RETURNED}), PlanStatus.RETURNED: frozenset(),
    PlanStatus.CANCELLED: frozenset(), }


@dataclass(frozen=True)
class Vehicle(Noted):
    vehicle_id: str
    capacity_boxes: int
    capacity_seats: int
    temp_min_celsius: float
    temp_max_celsius: float
    status: VehicleStatus = VehicleStatus.AVAILABLE


@dataclass(frozen=True)
class SessionPlan(Noted):
    plan_id: str
    session_id: str
    vehicle_id: str
    planned_departure_at: datetime
    planned_return_at: datetime
    expected_units: int
    status: PlanStatus = PlanStatus.PLANNED
    departed_at: datetime | None = None
    returned_at: datetime | None = None


@dataclass(frozen=True)
class CrewAssignment:
    plan_id: str
    actor: str
    role: CrewRole


@dataclass(frozen=True)
class ChecklistItem:
    plan_id: str
    item: str
    checked_by: str = ""
    checked_at: datetime | None = None

    @property
    def checked(self) -> bool:
        return self.checked_at is not None


@dataclass(frozen=True)
class RouteStop:
    plan_id: str
    sequence: int
    name: str
    arrives_at: datetime


def validate_vehicle(vehicle: Vehicle) -> Vehicle:
    """Normalise a vehicle, refusing impossible capacity or band."""
    low, high = vehicle.temp_min_celsius, vehicle.temp_max_celsius
    if math.isnan(low) or math.isnan(high):
        reject("refrigeration band must be numeric", "band_not_numeric")
    if low >= high:
        reject(f"refrigeration band {low}..{high} is inverted", "band_inverted")
    fleet_low, fleet_high = FLEET_BAND_CELSIUS
    if low < fleet_low or high > fleet_high:
        reject(f"band {low}..{high} exceeds fleet envelope {fleet_low}..{fleet_high}",
               "band_outside_envelope")
    boxes = validation.require_int_range(vehicle.capacity_boxes, "capacity_boxes",
                              minimum=1, maximum=MAX_VEHICLE_BOXES)
    # Two seats is the floor because lead and driver must be distinct.
    seats = validation.require_int_range(vehicle.capacity_seats, "capacity_seats",
                              minimum=2, maximum=MAX_VEHICLE_SEATS)
    vehicle_id = validation.require_identifier(vehicle.vehicle_id, "vehicle_id")
    return replace(vehicle, vehicle_id=vehicle_id, capacity_boxes=boxes,
                   capacity_seats=seats, notes=vehicle.notes.strip())


def vehicle_suits_collection(vehicle: Vehicle) -> bool:
    """True when the cold compartment can hold collected whole blood."""
    spec = COMPONENT_SPECS[ComponentType.WHOLE_BLOOD]
    return (vehicle.temp_min_celsius >= spec.storage_min_celsius
            and vehicle.temp_max_celsius <= spec.storage_max_celsius)


def validate_plan(plan: SessionPlan) -> SessionPlan:
    """Normalise a plan's identifiers, window, and expected yield."""
    require_all_aware(plan.planned_departure_at, plan.planned_return_at,
                      message="plan times must carry a timezone")
    require_ordered(plan.planned_departure_at, plan.planned_return_at,
                    start_field="planned_departure_at", end_field="planned_return_at")
    expected = validation.require_int_range(plan.expected_units, "expected_units",
                                 minimum=1, maximum=MAX_EXPECTED_UNITS)
    return replace(plan, plan_id=validation.require_identifier(plan.plan_id, "plan_id"),
                   session_id=validation.require_identifier(plan.session_id, "session_id"),
                   vehicle_id=validation.require_identifier(plan.vehicle_id, "vehicle_id"),
                   expected_units=expected, notes=plan.notes.strip())


def validate_crew_assignment(assignment: CrewAssignment) -> CrewAssignment:
    """Crew are actor names; the same name holds one role per plan."""
    return replace(assignment, plan_id=validation.require_identifier(assignment.plan_id, "plan_id"),
                   actor=validation.require_text(assignment.actor, "crew_actor"))


def normalise_checklist(plan_id: str, items: tuple[str, ...]) -> tuple[ChecklistItem, ...]:
    """Build the equipment checklist, refusing blanks and repeats."""
    if not items:
        reject("a plan needs at least one equipment checklist item", "no_checklist_items")
    cleaned = [validation.require_text(item, "checklist_item") for item in items]
    folded = [item.casefold() for item in cleaned]
    if len(set(folded)) != len(folded):
        reject("checklist items must not repeat", "duplicate_checklist_item")
    return tuple(ChecklistItem(plan_id, item) for item in cleaned)


def validate_route_stops(plan: SessionPlan, stops: tuple[RouteStop, ...]
) -> tuple[RouteStop, ...]:
    """Stops run in sequence inside the planned window, times rising."""
    if not stops:
        reject("a plan needs at least one route stop", "no_route_stops")
    cleaned: list[RouteStop] = []
    for position, stop in enumerate(stops, start=1):
        if stop.sequence != position:
            reject(f"route stop sequence {stop.sequence} is not {position}", "route_stop_sequence")
        require_all_aware(stop.arrives_at, message="route stop times must carry a timezone")
        if not plan.planned_departure_at <= stop.arrives_at <= plan.planned_return_at:
            reject(f"route stop {stop.name.strip()} falls outside the planned window",
                   "route_stop_outside_window")
        if cleaned and stop.arrives_at <= cleaned[-1].arrives_at:
            reject("route stop times must strictly increase", "route_stop_times_not_ordered")
        cleaned.append(replace(stop, name=validation.require_text(stop.name, "route_stop_name")))
    return tuple(cleaned)


def ensure_vehicle_transition(current: VehicleStatus, target: VehicleStatus) -> None:
    validation.ensure_transition(current, target, VEHICLE_TRANSITIONS, entity="vehicle")


def ensure_plan_transition(current: PlanStatus, target: PlanStatus) -> None:
    validation.ensure_transition(current, target, PLAN_TRANSITIONS, entity="plan")


def windows_overlap(first_start: datetime, first_end: datetime,
                    second_start: datetime, second_end: datetime) -> bool:
    """True when two claims intersect; touching windows do not clash."""
    return first_start < second_end and second_start < first_end


def plans_overlap(first: SessionPlan, second: SessionPlan) -> bool:
    return windows_overlap(first.planned_departure_at, first.planned_return_at,
                           second.planned_departure_at, second.planned_return_at)


def boxes_needed(expected_units: int) -> int:
    """Whole transport boxes the expected yield fills, rounding up."""
    if expected_units < 1:
        reject("expected units must be positive", "expected_units_out_of_range")
    return -(-expected_units // UNITS_PER_BOX)


def missing_crew_roles(crew: tuple[CrewAssignment, ...]) -> tuple[str, ...]:
    """Minimum-crew gaps: one lead and one driver, necessarily distinct
    because a crew actor holds a single role on a plan."""
    roles = {member.role for member in crew}
    return tuple(role.value for role in (CrewRole.LEAD, CrewRole.DRIVER) if role not in roles)


def outstanding_items(checklist: tuple[ChecklistItem, ...]) -> tuple[str, ...]:
    return tuple(entry.item for entry in checklist if not entry.checked)


@dataclass(frozen=True)
class PlanReadiness:
    plan_id: str
    status: PlanStatus
    ready: bool
    outstanding_items: tuple[str, ...]
    missing_roles: tuple[str, ...]
    vehicle_status: VehicleStatus
    boxes_needed: int
    capacity_boxes: int
    crew_size: int
    capacity_seats: int
    checked_items: int
    total_items: int


def assess_readiness(plan: SessionPlan, vehicle: Vehicle, crew: tuple[CrewAssignment, ...],
    checklist: tuple[ChecklistItem, ...]) -> PlanReadiness:
    """One readiness verdict shared by the check command and departure."""
    outstanding = outstanding_items(checklist)
    missing_roles = missing_crew_roles(crew)
    needed = boxes_needed(plan.expected_units)
    ready = (plan.status is PlanStatus.LOADED and not outstanding and not missing_roles
             and vehicle.status is VehicleStatus.AVAILABLE
             and needed <= vehicle.capacity_boxes and len(crew) <= vehicle.capacity_seats)
    checked_count = len(checklist) - len(outstanding)
    return PlanReadiness(plan.plan_id, plan.status, ready, outstanding, missing_roles,
                         vehicle.status, needed, vehicle.capacity_boxes, len(crew),
                         vehicle.capacity_seats, checked_count, len(checklist))
