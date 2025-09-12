"""Persistence for distribution route plans.

A recorded plan freezes the request (depot, vehicle envelope, every
delivery point), the sequence judged, its exact schedule, and the
feasibility verdict with reason codes. Optimising a plan never
rewrites it: the improved sequence is a new plan linked to its
source, so the planner's original order and the machine's order stay
side by side for audit. Every write carries actor and audit row in
one transaction; fractions are stored as exact text, never REAL.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from fractions import Fraction

from veinline.repository import Repository
from veinline.routes import (
    RouteEvaluation,
    RouteMethod,
    RouteRequest,
    StopSchedule,
    checked_request,
    evaluate_route,
)
from veinline.timeutil import require_aware
from veinline.validation import cleaned_record, require_identifier


@dataclass(frozen=True, kw_only=True)
class RoutePlanRecord:
    """One recorded sequencing; timing/cost fractions exact text."""

    plan_id: str
    source_plan_id: str | None
    method: RouteMethod
    vehicle_id: str
    depot_x_metres: int
    depot_y_metres: int
    capacity_units: int
    speed_metres_per_minute: int
    cold_chain_leg_minutes: int
    shift_minutes: int
    fixed_cost_minor: int
    cost_per_km_minor: int
    depart_at: datetime
    point_count: int
    load_units: int
    remaining_capacity_units: int
    total_distance_metres: int
    total_travel_minutes: Fraction
    total_wait_minutes: Fraction
    duration_minutes: Fraction
    cost_exact_minor: Fraction
    cost_minor: int
    feasible: bool
    reason_codes: tuple[str, ...]
    recorded_at: datetime
    actor: str
    notes: str = ""


@dataclass(frozen=True, kw_only=True)
class RouteStopRecord:
    """One sequenced stop as judged: point, leg, and schedule."""

    plan_id: str
    sequence: int
    point_id: str
    x_metres: int
    y_metres: int
    demand_units: int
    window_start_minutes: int
    window_end_minutes: int
    service_minutes: int
    leg_distance_metres: int
    leg_travel_minutes: Fraction
    arrival_minutes: Fraction
    wait_minutes: Fraction
    departure_minutes: Fraction
    cold_chain_remaining_minutes: Fraction
    load_after_units: int


@dataclass(frozen=True)
class RoutePlanAssessment:
    """A stored plan with the evaluation that produced it."""

    record: RoutePlanRecord
    evaluation: RouteEvaluation
    stops: tuple[RouteStopRecord, ...]


class RoutesStore(Repository):
    """Recorded route plans, their stops, optimisation, summary."""

    def record_plan(self, plan_id: str, request: RouteRequest, *,
                    depart_at: datetime, at: datetime, notes: str = "",
                    actor: str) -> RoutePlanAssessment:
        """Evaluate the planner's own order and record it whole."""
        checked = checked_request(request)
        return self._record(plan_id, checked, evaluate_route(checked),
                            RouteMethod.INPUT, None, depart_at=depart_at, at=at,
                            notes=notes, actor=actor)

    def _record(self, plan_id: str, checked: RouteRequest,
                evaluation: RouteEvaluation, method: RouteMethod,
                source_plan_id: str | None, *, depart_at: datetime,
                at: datetime, notes: str, actor: str) -> RoutePlanAssessment:
        require_aware(depart_at, message="depart_at must carry a timezone")
        van = checked.vehicle
        with self._write(actor, at) as recorder:
            self._require_new("route_plans", plan_id, "duplicate_route_plan")
            record = cleaned_record(RoutePlanRecord(
                plan_id=plan_id, source_plan_id=source_plan_id, method=method,
                vehicle_id=van.vehicle_id, depot_x_metres=checked.depot.x_metres,
                depot_y_metres=checked.depot.y_metres,
                capacity_units=van.capacity_units,
                speed_metres_per_minute=van.speed_metres_per_minute,
                cold_chain_leg_minutes=van.cold_chain_leg_minutes,
                shift_minutes=van.shift_minutes,
                fixed_cost_minor=van.fixed_cost_minor,
                cost_per_km_minor=van.cost_per_km_minor, depart_at=depart_at,
                point_count=len(evaluation.stops), load_units=evaluation.load_units,
                remaining_capacity_units=evaluation.remaining_capacity_units,
                total_distance_metres=evaluation.total_distance_metres,
                total_travel_minutes=evaluation.total_travel_minutes,
                total_wait_minutes=evaluation.total_wait_minutes,
                duration_minutes=evaluation.duration_minutes,
                cost_exact_minor=evaluation.cost_exact_minor,
                cost_minor=evaluation.cost_minor, feasible=evaluation.feasible,
                reason_codes=evaluation.reason_codes, recorded_at=at,
                actor=recorder, notes=notes), plan_id=require_identifier)
            self._insert("route_plans", record)
            stops = tuple(self._stop_record(record.plan_id, stop)
                          for stop in evaluation.stops)
            for stop in stops:
                self._insert("route_plan_stops", stop)
            verdict = "feasible" if evaluation.feasible else (
                "infeasible " + ",".join(evaluation.reason_codes))
            self._audit_event(
                recorder, f"route.{method.value}_recorded", record.plan_id,
                f"{van.vehicle_id} {evaluation.total_distance_metres}m "
                f"cost {evaluation.cost_minor} minor {verdict}")
        return RoutePlanAssessment(record, evaluation, stops)

    @staticmethod
    def _stop_record(plan_id: str, stop: StopSchedule) -> RouteStopRecord:
        point = stop.point
        return RouteStopRecord(
            plan_id=plan_id, sequence=stop.sequence, point_id=point.point_id,
            x_metres=point.x_metres, y_metres=point.y_metres,
            demand_units=point.demand_units,
            window_start_minutes=point.window_start_minutes,
            window_end_minutes=point.window_end_minutes,
            service_minutes=point.service_minutes,
            leg_distance_metres=stop.leg_distance_metres,
            leg_travel_minutes=stop.leg_travel_minutes,
            arrival_minutes=stop.arrival_minutes, wait_minutes=stop.wait_minutes,
            departure_minutes=stop.departure_minutes,
            cold_chain_remaining_minutes=stop.cold_chain_remaining_minutes,
            load_after_units=stop.load_after_units)

    def get_plan(self, plan_id: str) -> RoutePlanRecord:
        return self._get("route_plans", plan_id, "route_plan_not_found",
                         RoutePlanRecord)

    def list_plans(self, *, method: RouteMethod | None = None,
                   feasible: bool | None = None, limit: int = 100,
                   offset: int = 0) -> tuple[RoutePlanRecord, ...]:
        return self._page("route_plans", {"method": method, "feasible": feasible},
                          "recorded_at, plan_id", RoutePlanRecord,
                          limit=limit, offset=offset)

    def plan_stops(self, plan_id: str) -> tuple[RouteStopRecord, ...]:
        self.get_plan(plan_id)
        return self._query_records(
            RouteStopRecord,
            "SELECT * FROM route_plan_stops WHERE plan_id = ? ORDER BY sequence",
            (plan_id,))
