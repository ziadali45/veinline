"""Route domain: exact grid inputs, sequencing, and feasibility."""

from conftest import refused
from veinline.routes import (
    DeliveryPoint,
    GridPoint,
    RouteRequest,
    RouteVehicle,
    checked_point,
    checked_request,
    checked_vehicle,
    manhattan_metres,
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
