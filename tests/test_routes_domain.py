"""Route domain: exact grid inputs, sequencing, and feasibility."""

from fractions import Fraction

from conftest import refused
from veinline.routes import (
    DeliveryPoint,
    GridPoint,
    RouteRequest,
    RouteVehicle,
    checked_point,
    checked_request,
    checked_vehicle,
    evaluate_route,
    manhattan_metres,
    nearest_neighbour_order,
    optimise_route,
    route_cost,
    two_opt_order,
)


def point(point_id: str, x: int, y: int, *, demand: int = 5, start: int = 0,
          end: int = 480, service: int = 5) -> DeliveryPoint:
    return DeliveryPoint(point_id, x, y, demand, start, end, service)


def vehicle(**overrides: object) -> RouteVehicle:
    fields: dict[str, object] = {
        "vehicle_id": "VAN-1", "capacity_units": 40,
        "speed_metres_per_minute": 500, "cold_chain_leg_minutes": 60,
        "shift_minutes": 480, "fixed_cost_minor": 2500, "cost_per_km_minor": 90}
    fields.update(overrides)
    return RouteVehicle(**fields)  # type: ignore[arg-type]


def request(*points: DeliveryPoint, van: RouteVehicle | None = None,
            depot: GridPoint | None = None) -> RouteRequest:
    return RouteRequest(depot or GridPoint(0, 0), van or vehicle(), points)


def test_manhattan_distance_is_exact_grid_metres() -> None:
    assert manhattan_metres(0, 0, 3000, 4000) == 7000
    assert manhattan_metres(-1500, 2000, 1500, -2000) == 7000
    assert manhattan_metres(800, 800, 800, 800) == 0


def test_checked_request_normalises_and_keeps_order() -> None:
    checked = checked_request(request(point(" H-2 ", 1000, 0), point("H-1", 0, 1000)))
    assert [p.point_id for p in checked.points] == ["H-2", "H-1"]
    assert checked.vehicle.capacity_units == 40


def test_point_refusals_carry_stable_codes() -> None:
    refused("window_inverted", lambda: checked_point(point("H-1", 0, 0, start=90, end=30)))
    refused("invalid_demand_units", lambda: checked_point(point("H-1", 0, 0, demand=0)))
    refused("invalid_point_x_metres",
            lambda: checked_point(point("H-1", 2_000_001, 0)))
    refused("invalid_service_minutes",
            lambda: checked_point(point("H-1", 0, 0, service=-1)))
    refused("invalid_point_id", lambda: checked_point(point("H 1", 0, 0)))
    # A bool is not a demand of one unit, however Python spells it.
    refused("invalid_demand_units",
            lambda: checked_point(point("H-1", 0, 0, demand=True)))  # type: ignore[arg-type]


def test_vehicle_refusals_carry_stable_codes() -> None:
    refused("invalid_speed_metres_per_minute",
            lambda: checked_vehicle(vehicle(speed_metres_per_minute=0)))
    refused("invalid_capacity_units",
            lambda: checked_vehicle(vehicle(capacity_units=0)))
    refused("invalid_fixed_cost_minor",
            lambda: checked_vehicle(vehicle(fixed_cost_minor=-1)))
    refused("invalid_vehicle_id", lambda: checked_vehicle(vehicle(vehicle_id="")))


def test_request_refuses_empty_repeated_and_oversized_point_sets() -> None:
    refused("no_delivery_points", lambda: checked_request(request()))
    refused("duplicate_delivery_point",
            lambda: checked_request(request(point("H-1", 0, 0), point("H-1", 9, 9))))
    many = tuple(point(f"H-{n}", n, 0) for n in range(41))
    refused("too_many_delivery_points", lambda: checked_request(request(*many)))
    refused("invalid_depot_y_metres",
            lambda: checked_request(request(point("H-1", 0, 0),
                                            depot=GridPoint(0, -2_000_001))))


def test_evaluation_exact_schedule_wait_load_and_cost() -> None:
    # Depot (0,0) -> H-1 (3000,0): 6 min, waits to window 10, serves 5,
    # departs 15; -> H-2 (3000,4000): 8 min, arrives 23, serves 5,
    # departs 28; return 7000m = 14 min, back at 42. Distance 14000m.
    result = evaluate_route(request(
        point("H-1", 3000, 0, demand=10, start=10, end=60),
        point("H-2", 3000, 4000, demand=15, start=0, end=60)))
    assert result.feasible and result.reason_codes == ()
    assert result.sequence_ids == ("H-1", "H-2")
    first, second = result.stops
    assert (first.leg_distance_metres, first.leg_travel_minutes) == (3000, Fraction(6))
    assert (first.arrival_minutes, first.wait_minutes) == (Fraction(6), Fraction(4))
    assert first.service_start_minutes == 10 and first.departure_minutes == 15
    assert (first.load_after_units, second.load_after_units) == (15, 0)
    assert first.cold_chain_remaining_minutes == 54
    assert (second.arrival_minutes, second.departure_minutes) == (Fraction(23), Fraction(28))
    assert result.return_leg_distance_metres == 7000
    assert result.return_arrival_minutes == result.duration_minutes == 42
    assert result.total_distance_metres == 14000
    assert result.total_travel_minutes == 28 and result.total_wait_minutes == 4
    assert result.total_service_minutes == 10
    assert (result.load_units, result.remaining_capacity_units) == (25, 15)
    assert result.capacity_utilisation == Fraction(5, 8)
    # 2500 fixed + 14km * 90 = 3760 exactly, no rounding needed.
    assert result.cost_exact_minor == 3760 and result.cost_minor == 3760
    assert result.max_leg_travel_minutes == 14


def test_cost_rounds_up_once_to_whole_minor_units() -> None:
    exact, billed = route_cost(vehicle(), 1550)  # 2500 + 1.55km*90 = 2639.5
    assert exact == Fraction(5279, 2) and billed == 2640
    zero = evaluate_route(request(point("H-1", 0, 0, demand=1, service=0)))
    assert zero.total_distance_metres == 0 and zero.cost_minor == 2500


def test_infeasible_route_reports_every_reason_with_schedule() -> None:
    van = vehicle(capacity_units=10, cold_chain_leg_minutes=5, shift_minutes=30)
    result = evaluate_route(request(
        point("H-1", 4000, 0, demand=8, start=0, end=7, service=0),
        point("H-2", 4000, 4000, demand=8, start=0, end=480, service=0), van=van))
    assert not result.feasible
    # 8-min first leg misses the 7-min window and the 5-min cold
    # budget; load 16 > 10; return leg 16 min; back at 32 > shift 30.
    assert result.reason_codes == (
        "capacity_exceeded", "window_missed:H-1",
        "cold_chain_leg_exceeded:H-1", "cold_chain_leg_exceeded:H-2",
        "cold_chain_leg_exceeded:depot_return", "shift_exceeded")
    assert result.remaining_capacity_units == -6
    assert result.stops[0].cold_chain_remaining_minutes == -3


def test_single_demand_over_capacity_is_named() -> None:
    result = evaluate_route(request(point("H-BIG", 100, 0, demand=41, service=0)))
    assert result.reason_codes == ("capacity_exceeded",
                                   "demand_exceeds_capacity:H-BIG")


def test_order_must_be_a_permutation_of_the_points() -> None:
    req = request(point("H-1", 1000, 0), point("H-2", 2000, 0))
    refused("route_order_not_permutation",
            lambda: evaluate_route(req, [req.points[0]]))
    refused("route_order_not_permutation",
            lambda: evaluate_route(req, [req.points[0], req.points[0]]))
    refused("route_order_not_permutation",
            lambda: evaluate_route(req, [point("H-9", 0, 0), req.points[1]]))
    reversed_route = evaluate_route(req, list(reversed(req.points)))
    assert reversed_route.sequence_ids == ("H-2", "H-1")


def grid_request(**point_overrides: dict[str, object]) -> RouteRequest:
    """Six drops where greedy strands the far north-east point last."""
    spots = {"A": (8000, 2000), "B": (1000, 3000), "C": (5000, 1000),
             "D": (8000, 1000), "E": (0, 3000), "F": (7000, 8000)}
    return request(*[point(pid, x, y, demand=1, service=0,
                           **point_overrides.get(pid, {}))  # type: ignore[arg-type]
                     for pid, (x, y) in spots.items()])


def test_nearest_neighbour_then_two_opt_exact_sequence() -> None:
    req = grid_request()
    greedy = nearest_neighbour_order(req)
    assert [p.point_id for p in greedy] == ["E", "B", "C", "D", "A", "F"]
    result = optimise_route(req)
    assert result.nearest_evaluation.total_distance_metres == 36000
    # One reversal of the greedy tail (C,D,A,F -> F,A,D,C) is optimal.
    assert result.optimised_evaluation.sequence_ids == ("E", "B", "F", "A", "D", "C")
    assert result.optimised_evaluation.total_distance_metres == 32000
    assert result.two_opt_moves == 1
    assert result.distance_saved_vs_nearest_metres == 4000
    assert result.distance_saved_vs_input_metres == (
        result.input_evaluation.total_distance_metres - 32000)
    assert result.cost_saved_vs_input_minor == (
        result.input_evaluation.cost_minor
        - result.optimised_evaluation.cost_minor)
    assert result.optimised_evaluation.feasible
    # Deterministic: the same request optimises identically twice.
    assert optimise_route(req) == result


def test_nearest_neighbour_ties_break_by_point_id() -> None:
    req = request(point("H-2", 1000, 0), point("H-1", 0, 1000))
    assert [p.point_id for p in nearest_neighbour_order(req)] == ["H-1", "H-2"]


def test_two_opt_never_trades_feasibility_for_distance() -> None:
    # C must start by minute 30: greedy reaches it at 20, the shorter
    # reversal at 52, so optimisation keeps a feasible sequence.
    result = optimise_route(grid_request(C={"end": 30}))
    assert result.nearest_evaluation.feasible
    assert result.optimised_evaluation.feasible
    assert result.optimised_evaluation.sequence_ids != ("E", "B", "F", "A", "D", "C")


def test_two_opt_still_shortens_an_infeasible_route() -> None:
    # Capacity cannot be fixed by ordering; distance still improves
    # and the capacity reason survives optimisation untouched.
    spots = grid_request()
    overloaded = RouteRequest(spots.depot, vehicle(capacity_units=3), spots.points)
    result = optimise_route(overloaded)
    assert not result.optimised_evaluation.feasible
    assert result.optimised_evaluation.reason_codes == ("capacity_exceeded",)
    assert result.optimised_evaluation.total_distance_metres == 32000


def test_two_opt_on_single_point_is_a_no_op() -> None:
    req = request(point("H-1", 1000, 1000, service=0))
    order, moves = two_opt_order(req, req.points)
    assert [p.point_id for p in order] == ["H-1"] and moves == 0
    assert optimise_route(req).two_opt_moves == 0
