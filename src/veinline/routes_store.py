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

from veinline.records import Noted
from veinline.repository import Repository
from veinline.routes import (
    DeliveryPoint,
    GridPoint,
    OptimisationResult,
    RouteEvaluation,
    RouteMethod,
    RouteRequest,
    RouteVehicle,
    StopSchedule,
    checked_request,
    evaluate_route,
    optimise_route,
)
from veinline.timeutil import require_aware
from veinline.validation import cleaned_record, require_identifier


@dataclass(frozen=True, kw_only=True)
class RoutePlanRecord(Noted):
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
        return self._record(plan_id, checked, evaluate_route(checked), RouteMethod.INPUT,
                            None, depart_at=depart_at, at=at, notes=notes, actor=actor)

    def _record(self, plan_id: str, checked: RouteRequest,
                evaluation: RouteEvaluation, method: RouteMethod,
                source_plan_id: str | None, *, depart_at: datetime,
                at: datetime, notes: str, actor: str) -> RoutePlanAssessment:
        require_aware(depart_at, message="depart_at must carry a timezone")
        vehicle = checked.vehicle
        with self._write(actor, at) as recorder:
            self._require_new("route_plans", plan_id, "duplicate_route_plan")
            record = cleaned_record(RoutePlanRecord(
                plan_id=plan_id, source_plan_id=source_plan_id, method=method,
                vehicle_id=vehicle.vehicle_id, depot_x_metres=checked.depot.x_metres,
                depot_y_metres=checked.depot.y_metres,
                capacity_units=vehicle.capacity_units,
                speed_metres_per_minute=vehicle.speed_metres_per_minute,
                cold_chain_leg_minutes=vehicle.cold_chain_leg_minutes,
                shift_minutes=vehicle.shift_minutes,
                fixed_cost_minor=vehicle.fixed_cost_minor,
                cost_per_km_minor=vehicle.cost_per_km_minor, depart_at=depart_at,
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
                f"{vehicle.vehicle_id} {evaluation.total_distance_metres}m "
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


    def optimise_plan(self, source_plan_id: str, plan_id: str, *,
                       at: datetime, depart_at: datetime | None = None,
                       notes: str = "", actor: str) -> OptimisedRouteAssessment:
        """Optimise a recorded plan into a new linked plan.

        The source keeps its sequence and verdict untouched; the new
        plan carries the nearest-neighbour + 2-opt sequence, the same
        vehicle envelope and points, and savings against the source
        order in the returned comparison.
        """
        source = self.get_plan(source_plan_id)
        request = _request_from(source, self.plan_stops(source_plan_id))
        optimisation = optimise_route(request)  # validates the rebuild
        assessment = self._record(
            plan_id, checked_request(request), optimisation.optimised_evaluation,
            RouteMethod.OPTIMISED, source_plan_id,
            depart_at=depart_at or source.depart_at, at=at, notes=notes, actor=actor)
        return OptimisedRouteAssessment(assessment, source, optimisation)

    def summary(self, plan_id: str | None = None) -> RouteSummary:
        """Totals over one plan or every recorded plan.

        Savings sum each optimised plan against its source, even when
        the scope is the optimised plan alone, so a scoped summary
        still answers what optimisation bought.
        """
        plans = ((self.get_plan(plan_id),) if plan_id is not None else self._query_records(
            RoutePlanRecord,
            "SELECT * FROM route_plans ORDER BY recorded_at, plan_id", ()))
        saved_distance = saved_cost = 0
        for plan in plans:
            if plan.source_plan_id is not None:
                source = self.get_plan(plan.source_plan_id)
                saved_distance += source.total_distance_metres - plan.total_distance_metres
                saved_cost += source.cost_minor - plan.cost_minor
        infeasible = tuple(plan.plan_id for plan in plans if not plan.feasible)
        return RouteSummary(
            plan_count=len(plans), feasible_count=len(plans) - len(infeasible),
            infeasible_count=len(infeasible),
            optimised_count=sum(p.method is RouteMethod.OPTIMISED for p in plans),
            total_distance_metres=sum(p.total_distance_metres for p in plans),
            total_cost_minor=sum(p.cost_minor for p in plans),
            total_load_units=sum(p.load_units for p in plans),
            distance_saved_metres=saved_distance, cost_saved_minor=saved_cost,
            infeasible_plan_ids=infeasible)

@dataclass(frozen=True)
class OptimisedRouteAssessment:
    """A stored optimised plan beside its source and comparison."""

    assessment: RoutePlanAssessment
    source: RoutePlanRecord
    optimisation: OptimisationResult


@dataclass(frozen=True)
class RouteSummary:
    """Aggregate over recorded plans in scope, savings included."""

    plan_count: int
    feasible_count: int
    infeasible_count: int
    optimised_count: int
    total_distance_metres: int
    total_cost_minor: int
    total_load_units: int
    distance_saved_metres: int
    cost_saved_minor: int
    infeasible_plan_ids: tuple[str, ...]


def _request_from(record: RoutePlanRecord,
                  stops: tuple[RouteStopRecord, ...]) -> RouteRequest:
    """Rebuild the exact request a recorded plan was judged from."""
    vehicle = RouteVehicle(
        vehicle_id=record.vehicle_id, capacity_units=record.capacity_units,
        speed_metres_per_minute=record.speed_metres_per_minute,
        cold_chain_leg_minutes=record.cold_chain_leg_minutes,
        shift_minutes=record.shift_minutes, fixed_cost_minor=record.fixed_cost_minor,
        cost_per_km_minor=record.cost_per_km_minor)
    points = tuple(DeliveryPoint(
        stop.point_id, GridPoint(stop.x_metres, stop.y_metres), stop.demand_units,
        stop.window_start_minutes, stop.window_end_minutes, stop.service_minutes)
        for stop in stops)
    return RouteRequest(GridPoint(record.depot_x_metres, record.depot_y_metres),
                        vehicle, points)
