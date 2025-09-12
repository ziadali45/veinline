"""Route store: recorded plans, stops, audit, and optimisation."""

from datetime import datetime, timedelta, timezone
from fractions import Fraction

from conftest import ACTOR, NOW, refused
from test_routes_domain import grid_request, point, request, vehicle
from veinline.routes import RouteMethod
from veinline.routes_store import RoutesStore
from veinline.store import Store

DEPART = NOW + timedelta(hours=1)


def record(store: Store, plan_id: str = "R-1", **kwargs: object) -> object:
    req = kwargs.pop("req", None) or request(
        point("H-1", 3000, 0, demand=10, start=10, end=60),
        point("H-2", 3000, 4000, demand=15, end=60))
    return RoutesStore(store).record_plan(
        plan_id, req, depart_at=DEPART, at=NOW, actor=ACTOR, **kwargs)  # type: ignore[arg-type]


def test_record_plan_freezes_evaluation_stops_and_audit(store: Store) -> None:
    result = record(store, notes=" morning run ")
    record_row, evaluation = result.record, result.evaluation  # type: ignore[attr-defined]
    assert record_row.method is RouteMethod.INPUT
    assert record_row.source_plan_id is None
    assert record_row.total_distance_metres == 14000
    assert record_row.cost_exact_minor == Fraction(3760)
    assert record_row.feasible and record_row.reason_codes == ()
    assert record_row.notes == "morning run" and record_row.actor == ACTOR
    assert [s.point_id for s in result.stops] == ["H-1", "H-2"]  # type: ignore[attr-defined]
    assert result.stops[0].wait_minutes == Fraction(4)  # type: ignore[attr-defined]
    assert evaluation.sequence_ids == ("H-1", "H-2")
    routes = RoutesStore(store)
    assert routes.get_plan("R-1") == record_row
    assert routes.plan_stops("R-1") == result.stops  # type: ignore[attr-defined]
    assert [p.plan_id for p in routes.list_plans(feasible=True)] == ["R-1"]
    assert routes.list_plans(feasible=False) == ()
    assert routes.list_plans(method=RouteMethod.OPTIMISED) == ()
    audit = store.query("SELECT action, entity_type, entity_id FROM audit_log")
    assert [(r[0], r[1], r[2]) for r in audit] == [
        ("route.input_recorded", "route", "R-1")]


def test_record_infeasible_plan_keeps_reason_codes(store: Store) -> None:
    req = request(point("H-1", 4000, 0, demand=41, end=7, service=0))
    result = record(store, req=req)
    assert not result.record.feasible  # type: ignore[attr-defined]
    assert result.record.reason_codes == (  # type: ignore[attr-defined]
        "capacity_exceeded", "demand_exceeds_capacity:H-1", "window_missed:H-1")
    assert [p.plan_id for p in RoutesStore(store).list_plans(feasible=False)] == ["R-1"]


def test_record_plan_refusals(store: Store) -> None:
    record(store)
    refused("duplicate_route_plan", lambda: record(store))
    refused("route_plan_not_found", lambda: RoutesStore(store).get_plan("R-9"))
    refused("route_plan_not_found", lambda: RoutesStore(store).plan_stops("R-9"))
    naive = datetime(2026, 12, 24, 10, 30)
    refused("naive_datetime", lambda: RoutesStore(store).record_plan(
        "R-2", request(point("H-1", 0, 0)), depart_at=naive, at=NOW, actor=ACTOR))
    refused("blank_actor", lambda: RoutesStore(store).record_plan(
        "R-2", request(point("H-1", 0, 0)), depart_at=DEPART, at=NOW, actor=" "))
    refused("invalid_plan_id", lambda: record(store, "R 2"))
    assert store.scalar("SELECT COUNT(*) FROM route_plans") == 1
    assert DEPART.tzinfo is timezone.utc and vehicle().capacity_units == 40
    assert grid_request().points[0].point_id == "A"
