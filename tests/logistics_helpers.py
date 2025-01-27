"""Factories for mobile logistics tests, seeded through real creators."""

from __future__ import annotations

from datetime import datetime, timezone

from conftest import ACTOR
from donation_helpers import make_session
from veinline.logistics import RouteStop, SessionPlan, Vehicle
from veinline.logistics_store import LogisticsStore
from veinline.session_store import SessionStore
from veinline.store import Store

DEPARTS = datetime(2026, 12, 20, 7, 30, tzinfo=timezone.utc)
RETURNS = datetime(2026, 12, 20, 18, 30, tzinfo=timezone.utc)
ITEMS = ("blood bags", "labels", "temperature logger")


def make_vehicle(vehicle_id: str = "VAN-1", **overrides: object) -> Vehicle:
    fields: dict[str, object] = {"vehicle_id": vehicle_id, "capacity_boxes": 6,
        "capacity_seats": 8, "temp_min_celsius": 2.0, "temp_max_celsius": 6.0, **overrides}
    return Vehicle(**fields)  # type: ignore[arg-type]


def make_plan(plan_id: str = "PLAN-1", **overrides: object) -> SessionPlan:
    fields: dict[str, object] = {"plan_id": plan_id, "session_id": "S-1",
        "vehicle_id": "VAN-1", "planned_departure_at": DEPARTS,
        "planned_return_at": RETURNS, "expected_units": 35, **overrides}
    return SessionPlan(**fields)  # type: ignore[arg-type]


def make_stops(plan_id: str = "PLAN-1") -> tuple[RouteStop, ...]:
    return (RouteStop(plan_id, 1, "Depot", DEPARTS),
        RouteStop(plan_id, 2, "North Hall", datetime(2026, 12, 20, 8, 15, tzinfo=timezone.utc)),
        RouteStop(plan_id, 3, "Depot", RETURNS))


def seed_plan(store: Store, *, session_capacity: int = 40) -> LogisticsStore:
    """One session, one vehicle, and one planned trip joining them."""
    SessionStore(store).create_session(make_session(capacity=session_capacity), actor=ACTOR)
    logistics = LogisticsStore(store)
    logistics.add_vehicle(make_vehicle(), actor=ACTOR)
    logistics.create_plan(make_plan(), ITEMS, make_stops(), actor=ACTOR)
    return logistics
