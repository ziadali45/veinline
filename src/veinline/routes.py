"""Delivery route evaluation and optimisation.

Points, vehicles, and requests live in veinline.routes_model and
are re-exported here."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from fractions import Fraction
from math import ceil

from veinline.failures import reject
from veinline.records import Reasoned
from veinline.routes_model import (
    MAX_CAPACITY_UNITS,
    MAX_COST_PER_KM_MINOR,
    MAX_DEMAND_UNITS,
    MAX_FIXED_COST_MINOR,
    MAX_GRID_METRES,
    MAX_ROUTE_POINTS,
    MAX_SERVICE_MINUTES,
    MAX_SPEED_METRES_PER_MINUTE,
    MAX_WINDOW_MINUTES,
    DeliveryPoint,
    GridPoint,
    RouteMethod,
    RouteRequest,
    RouteVehicle,
    checked_point,
    checked_request,
    checked_vehicle,
    manhattan_metres,
)

__all__ = [
    "MAX_CAPACITY_UNITS",
    "MAX_COST_PER_KM_MINOR",
    "MAX_DEMAND_UNITS",
    "MAX_FIXED_COST_MINOR",
    "MAX_GRID_METRES",
    "MAX_ROUTE_POINTS",
    "MAX_SERVICE_MINUTES",
    "MAX_SPEED_METRES_PER_MINUTE",
    "MAX_WINDOW_MINUTES",
    "DeliveryPoint",
    "GridPoint",
    "OptimisationResult",
    "RouteEvaluation",
    "RouteMethod",
    "RouteRequest",
    "RouteVehicle",
    "StopSchedule",
    "checked_point",
    "checked_request",
    "checked_vehicle",
    "evaluate_route",
    "manhattan_metres",
    "nearest_neighbour_order",
    "optimise_route",
    "route_cost",
    "two_opt_order",
]

@dataclass(frozen=True)
class StopSchedule:
    """One sequenced stop with its leg, timing, and load after drop."""

    sequence: int
    point: DeliveryPoint
    leg_distance_metres: int
    leg_travel_minutes: Fraction
    arrival_minutes: Fraction
    wait_minutes: Fraction
    departure_minutes: Fraction
    load_after_units: int
    cold_chain_remaining_minutes: Fraction

    @property
    def service_start_minutes(self) -> Fraction:
        return self.arrival_minutes + self.wait_minutes


@dataclass(frozen=True)
class RouteEvaluation(Reasoned):
    """A sequenced route judged whole: timing, load, cost, verdict."""

    stops: tuple[StopSchedule, ...]
    return_leg_distance_metres: int
    return_travel_minutes: Fraction
    return_arrival_minutes: Fraction
    total_distance_metres: int
    total_travel_minutes: Fraction
    total_wait_minutes: Fraction
    total_service_minutes: int
    load_units: int
    remaining_capacity_units: int
    capacity_utilisation: Fraction
    cost_exact_minor: Fraction
    cost_minor: int
    feasible: bool

    @property
    def sequence_ids(self) -> tuple[str, ...]:
        return tuple(stop.point.point_id for stop in self.stops)

    @property
    def duration_minutes(self) -> Fraction:
        return self.return_arrival_minutes

    @property
    def max_leg_travel_minutes(self) -> Fraction:
        legs = [stop.leg_travel_minutes for stop in self.stops]
        return max([*legs, self.return_travel_minutes])


def route_cost(vehicle: RouteVehicle, total_distance_metres: int
               ) -> tuple[Fraction, int]:
    """Exact cost and its whole-minor ceiling for a driven distance.

    Fixed cost plus per-kilometre rate over exact metres; the exact
    Fraction is authoritative and ``cost_minor`` rounds it up once,
    so a route never bills less than it costs.
    """
    exact = vehicle.fixed_cost_minor + Fraction(
        total_distance_metres * vehicle.cost_per_km_minor, 1000)
    return exact, ceil(exact)


def _sequenced(checked: RouteRequest,
               order: Sequence[DeliveryPoint] | None) -> tuple[DeliveryPoint, ...]:
    """The order to judge, refusing anything but a true permutation."""
    if order is None:
        return checked.points
    by_id = {point.point_id: point for point in checked.points}
    ids = [point.point_id.strip() for point in order]
    if len(ids) != len(by_id) or set(ids) != set(by_id):
        reject("route order must list every delivery point exactly once",
               "route_order_not_permutation")
    return tuple(by_id[point_id] for point_id in ids)


def evaluate_route(request: RouteRequest,
                   order: Sequence[DeliveryPoint] | None = None) -> RouteEvaluation:
    """Sequence ``order`` (default input order) and judge it whole.

    Waiting for a window is schedule, not lateness; starting service
    after the window ends, a leg over the cold-chain budget, load
    over capacity, or returning after the shift each add a reason
    code and make the route infeasible, with the full schedule still
    returned so the planner sees by how much.
    """
    checked = checked_request(request)
    return _evaluate(checked, _sequenced(checked, order))


def _evaluate(checked: RouteRequest,
              sequenced: tuple[DeliveryPoint, ...]) -> RouteEvaluation:
    """Judge an already-checked request in an already-checked order.

    The optimiser evaluates hundreds of candidate reversals; routing
    them through here means validation runs once per request, not
    once per candidate.
    """
    van = checked.vehicle
    load = sum(point.demand_units for point in sequenced)
    reasons: list[str] = []
    if load > van.capacity_units:
        reasons.append("capacity_exceeded")
    reasons += [f"demand_exceeds_capacity:{point.point_id}" for point in sequenced
                if point.demand_units > van.capacity_units]
    stops: list[StopSchedule] = []
    clock, carried, here = Fraction(0), load, checked.depot
    for sequence, point in enumerate(sequenced, start=1):
        leg = manhattan_metres(here.x_metres, here.y_metres,
                               point.x_metres, point.y_metres)
        travel = Fraction(leg, van.speed_metres_per_minute)
        arrival = clock + travel
        wait = max(Fraction(0), Fraction(point.window_start_minutes) - arrival)
        if arrival + wait > point.window_end_minutes:
            reasons.append(f"window_missed:{point.point_id}")
        if travel > van.cold_chain_leg_minutes:
            reasons.append(f"cold_chain_leg_exceeded:{point.point_id}")
        carried -= point.demand_units
        departure = arrival + wait + point.service_minutes
        stops.append(StopSchedule(
            sequence, point, leg, travel, arrival, wait, departure, carried,
            Fraction(van.cold_chain_leg_minutes) - travel))
        clock, here = departure, point.location
    return_leg = manhattan_metres(here.x_metres, here.y_metres,
                                  checked.depot.x_metres, checked.depot.y_metres)
    return_travel = Fraction(return_leg, van.speed_metres_per_minute)
    if return_travel > van.cold_chain_leg_minutes:
        reasons.append("cold_chain_leg_exceeded:depot_return")
    return_arrival = clock + return_travel
    if return_arrival > van.shift_minutes:
        reasons.append("shift_exceeded")
    distance = sum(stop.leg_distance_metres for stop in stops) + return_leg
    exact_cost, cost_minor = route_cost(van, distance)
    return RouteEvaluation(
        stops=tuple(stops), return_leg_distance_metres=return_leg,
        return_travel_minutes=return_travel, return_arrival_minutes=return_arrival,
        total_distance_metres=distance,
        total_travel_minutes=sum((s.leg_travel_minutes for s in stops), return_travel),
        total_wait_minutes=sum((s.wait_minutes for s in stops), Fraction(0)),
        total_service_minutes=sum(s.point.service_minutes for s in stops),
        load_units=load, remaining_capacity_units=van.capacity_units - load,
        capacity_utilisation=Fraction(load, van.capacity_units),
        cost_exact_minor=exact_cost, cost_minor=cost_minor,
        feasible=not reasons, reason_codes=tuple(reasons))


def nearest_neighbour_order(request: RouteRequest) -> tuple[DeliveryPoint, ...]:
    """Greedy construction: nearest unvisited point, id breaks ties.

    Distance only -- windows and capacity are judged by evaluation
    afterwards, so a greedy order that strands a tight window shows
    up as infeasible rather than being quietly reordered here.
    """
    return _nearest(checked_request(request))


def _nearest(checked: RouteRequest) -> tuple[DeliveryPoint, ...]:
    remaining, here = list(checked.points), checked.depot
    ordered: list[DeliveryPoint] = []
    while remaining:
        nxt = min(remaining, key=lambda p: (
            manhattan_metres(here.x_metres, here.y_metres, p.x_metres, p.y_metres),
            p.point_id))
        ordered.append(nxt)
        remaining.remove(nxt)
        here = nxt.location
    return tuple(ordered)


def _score(evaluation: RouteEvaluation) -> tuple[int, int, int]:
    """2-opt objective: feasibility, then violations, then distance."""
    return (0 if evaluation.feasible else 1, len(evaluation.reason_codes),
            evaluation.total_distance_metres)


def two_opt_order(request: RouteRequest, order: Sequence[DeliveryPoint]
                  ) -> tuple[tuple[DeliveryPoint, ...], int]:
    """Improve ``order`` by segment reversals until none helps.

    First-improvement scan in fixed (start, end) order, restarting
    after each accepted reversal; a reversal is accepted only when
    its score is strictly lower, so the scan always terminates and
    the same request always optimises to the same sequence. The
    returned count is the number of accepted reversals.
    """
    checked = checked_request(request)
    return _two_opt(checked, _sequenced(checked, order))


def _two_opt(checked: RouteRequest, sequenced: tuple[DeliveryPoint, ...]
             ) -> tuple[tuple[DeliveryPoint, ...], int]:
    incumbent = list(sequenced)
    best = _score(_evaluate(checked, sequenced))
    moves = 0
    improved = True
    while improved:
        improved = False
        for start in range(len(incumbent)):
            for end in range(start + 1, len(incumbent)):
                candidate = (incumbent[:start] + incumbent[start:end + 1][::-1]
                             + incumbent[end + 1:])
                score = _score(_evaluate(checked, tuple(candidate)))
                if score < best:
                    incumbent, best, moves, improved = candidate, score, moves + 1, True
                    break
            if improved:
                break
    return tuple(incumbent), moves


@dataclass(frozen=True)
class OptimisationResult:
    """Input, greedy, and 2-opt evaluations of one request, compared."""

    input_evaluation: RouteEvaluation
    nearest_evaluation: RouteEvaluation
    optimised_evaluation: RouteEvaluation
    two_opt_moves: int

    @property
    def distance_saved_vs_input_metres(self) -> int:
        return (self.input_evaluation.total_distance_metres
                - self.optimised_evaluation.total_distance_metres)

    @property
    def distance_saved_vs_nearest_metres(self) -> int:
        return (self.nearest_evaluation.total_distance_metres
                - self.optimised_evaluation.total_distance_metres)

    @property
    def cost_saved_vs_input_minor(self) -> int:
        return self.input_evaluation.cost_minor - self.optimised_evaluation.cost_minor


def optimise_route(request: RouteRequest) -> OptimisationResult:
    """Nearest-neighbour construction, then 2-opt improvement."""
    checked = checked_request(request)
    greedy = _nearest(checked)
    improved, moves = _two_opt(checked, greedy)
    return OptimisationResult(_evaluate(checked, checked.points),
                              _evaluate(checked, greedy),
                              _evaluate(checked, improved), moves)
