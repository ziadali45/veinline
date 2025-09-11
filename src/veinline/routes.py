"""Distribution route optimisation on an exact depot grid.

Delivery points carry grid coordinates in whole metres east/north of
an arbitrary origin. Distance is Manhattan (``|dx| + |dy|`` metres):
the city-block distance a van actually drives between grid streets,
and exact in integers -- no haversine float, no rounded kilometre
ever enters sequencing, timing, or cost. Travel minutes are exact
Fractions (metres over metres-per-minute), windows are whole minutes
after departure, and cost is exact minor units with one stated
rounding (up to the next minor unit) at the very end.

Feasibility is judged, never assumed: capacity, each point's window,
the cold-chain budget for every leg (depot out, between points, and
the return), and the whole shift. An infeasible route is an ordinary
planning answer carrying stable reason codes, not an exception; only
malformed input (blank ids, inverted windows, impossible speeds) is
refused. Optimisation is nearest-neighbour construction followed by
2-opt reversal improvement, scored lexicographically so a shorter
route never buys its distance with a new infeasibility.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, replace
from fractions import Fraction
from math import ceil

from veinline.failures import reject
from veinline.validation import ParseableEnum, require_identifier, require_int_range

MAX_ROUTE_POINTS = 40
MAX_GRID_METRES = 2_000_000
MAX_DEMAND_UNITS = 10_000
MAX_CAPACITY_UNITS = 100_000
MAX_WINDOW_MINUTES = 10_080  # one week after departure
MAX_SERVICE_MINUTES = 480
MAX_SPEED_METRES_PER_MINUTE = 3_000  # 180 km/h, beyond any van
MAX_FIXED_COST_MINOR = 1_000_000_000
MAX_COST_PER_KM_MINOR = 1_000_000


class RouteMethod(ParseableEnum):
    """How a stored sequence was produced."""

    INPUT = "input"  # the planner's own order, evaluated as given
    OPTIMISED = "optimised"  # nearest-neighbour, then 2-opt


def _whole(value: int, field: str, *, minimum: int, maximum: int) -> int:
    """A genuine int in range; bool/float lookalikes are refused."""
    if isinstance(value, bool) or not isinstance(value, int):
        reject(f"{field} must be a whole number, got {value!r}", f"invalid_{field}")
    return require_int_range(value, field, minimum=minimum, maximum=maximum,
                             code=f"invalid_{field}")


@dataclass(frozen=True)
class GridPoint:
    """A depot location on the metre grid."""

    x_metres: int
    y_metres: int


@dataclass(frozen=True)
class DeliveryPoint:
    """One drop: load, grid position, window, and doorstep time.

    The window bounds service *start*: arriving early waits, arriving
    after ``window_end_minutes`` misses the window even if the van
    could still unload.
    """

    point_id: str
    x_metres: int
    y_metres: int
    demand_units: int
    window_start_minutes: int
    window_end_minutes: int
    service_minutes: int = 0


@dataclass(frozen=True)
class RouteVehicle:
    """The van and its operating envelope for one route."""

    vehicle_id: str
    capacity_units: int
    speed_metres_per_minute: int
    cold_chain_leg_minutes: int
    shift_minutes: int
    fixed_cost_minor: int = 0
    cost_per_km_minor: int = 0


@dataclass(frozen=True)
class RouteRequest:
    depot: GridPoint
    vehicle: RouteVehicle
    points: tuple[DeliveryPoint, ...]


def _checked_grid(x_metres: int, y_metres: int, owner: str) -> tuple[int, int]:
    return (_whole(x_metres, f"{owner}_x_metres", minimum=-MAX_GRID_METRES,
                   maximum=MAX_GRID_METRES),
            _whole(y_metres, f"{owner}_y_metres", minimum=-MAX_GRID_METRES,
                   maximum=MAX_GRID_METRES))


def checked_point(point: DeliveryPoint) -> DeliveryPoint:
    """Normalise one delivery point, refusing impossible windows."""
    x_metres, y_metres = _checked_grid(point.x_metres, point.y_metres, "point")
    start = _whole(point.window_start_minutes, "window_start_minutes",
                   minimum=0, maximum=MAX_WINDOW_MINUTES)
    end = _whole(point.window_end_minutes, "window_end_minutes",
                  minimum=0, maximum=MAX_WINDOW_MINUTES)
    if end < start:
        reject(f"window {start}..{end} for {point.point_id} is inverted",
               "window_inverted")
    return replace(
        point, point_id=require_identifier(point.point_id, "point_id"),
        x_metres=x_metres, y_metres=y_metres,
        demand_units=_whole(point.demand_units, "demand_units", minimum=1,
                            maximum=MAX_DEMAND_UNITS),
        window_start_minutes=start, window_end_minutes=end,
        service_minutes=_whole(point.service_minutes, "service_minutes",
                               minimum=0, maximum=MAX_SERVICE_MINUTES))


def checked_vehicle(vehicle: RouteVehicle) -> RouteVehicle:
    """Normalise the vehicle envelope; zero speed never divides."""
    return replace(
        vehicle, vehicle_id=require_identifier(vehicle.vehicle_id, "vehicle_id"),
        capacity_units=_whole(vehicle.capacity_units, "capacity_units", minimum=1,
                              maximum=MAX_CAPACITY_UNITS),
        speed_metres_per_minute=_whole(
            vehicle.speed_metres_per_minute, "speed_metres_per_minute", minimum=1,
            maximum=MAX_SPEED_METRES_PER_MINUTE),
        cold_chain_leg_minutes=_whole(vehicle.cold_chain_leg_minutes,
                                      "cold_chain_leg_minutes", minimum=1,
                                      maximum=MAX_WINDOW_MINUTES),
        shift_minutes=_whole(vehicle.shift_minutes, "shift_minutes", minimum=1,
                             maximum=MAX_WINDOW_MINUTES),
        fixed_cost_minor=_whole(vehicle.fixed_cost_minor, "fixed_cost_minor",
                                minimum=0, maximum=MAX_FIXED_COST_MINOR),
        cost_per_km_minor=_whole(vehicle.cost_per_km_minor, "cost_per_km_minor",
                                 minimum=0, maximum=MAX_COST_PER_KM_MINOR))


def checked_request(request: RouteRequest) -> RouteRequest:
    """Normalise a whole request: unique points, bounded count."""
    if not request.points:
        reject("a route needs at least one delivery point", "no_delivery_points")
    if len(request.points) > MAX_ROUTE_POINTS:
        reject(f"a route holds at most {MAX_ROUTE_POINTS} delivery points",
               "too_many_delivery_points")
    points = tuple(checked_point(point) for point in request.points)
    seen: set[str] = set()
    for point in points:
        if point.point_id in seen:
            reject(f"delivery point {point.point_id} repeats", "duplicate_delivery_point")
        seen.add(point.point_id)
    depot_x, depot_y = _checked_grid(request.depot.x_metres, request.depot.y_metres,
                                     "depot")
    return RouteRequest(GridPoint(depot_x, depot_y), checked_vehicle(request.vehicle),
                        points)


def manhattan_metres(from_x: int, from_y: int, to_x: int, to_y: int) -> int:
    """Exact grid distance in metres between two grid positions."""
    return abs(to_x - from_x) + abs(to_y - from_y)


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
class RouteEvaluation:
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
    reason_codes: tuple[str, ...]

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
    van = checked.vehicle
    sequenced = _sequenced(checked, order)
    load = sum(point.demand_units for point in sequenced)
    reasons: list[str] = []
    if load > van.capacity_units:
        reasons.append("capacity_exceeded")
    reasons += [f"demand_exceeds_capacity:{point.point_id}" for point in sequenced
                if point.demand_units > van.capacity_units]
    stops: list[StopSchedule] = []
    clock, carried = Fraction(0), load
    here_x, here_y = checked.depot.x_metres, checked.depot.y_metres
    for sequence, point in enumerate(sequenced, start=1):
        leg = manhattan_metres(here_x, here_y, point.x_metres, point.y_metres)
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
        clock, here_x, here_y = departure, point.x_metres, point.y_metres
    return_leg = manhattan_metres(here_x, here_y, checked.depot.x_metres,
                                  checked.depot.y_metres)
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
