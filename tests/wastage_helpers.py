"""Seeding helpers for wastage store and CLI tests."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from conftest import ACTOR, seed_donation, seed_unit
from veinline.location_store import LocationStore
from veinline.locations import LocationKind, StorageLocation
from veinline.store import Store
from veinline.timeutil import format_datetime

NOW = datetime(2026, 12, 24, 9, 30, tzinfo=timezone.utc)


def make_location(store: Store, location_id: str = "FRIDGE-1") -> str:
    LocationStore(store).create_location(
        StorageLocation(location_id, f"Fridge {location_id}", LocationKind.REFRIGERATOR,
                        2.0, 6.0, 100), actor=ACTOR)
    return location_id


def seed_wastage_unit(store: Store, unit_id: str, *, component_type: str = "red_cells",
                      blood_group: str = "O-", status: str = "available",
                      location_id: str | None = "FRIDGE-1",
                      collected_days_ago: int = 10, expires_in_days: int = 20) -> str:
    """One unit (with its donation) ready to waste, issue, or expire."""
    donation_id = f"DON-{unit_id}"
    if not store.exists("SELECT 1 FROM donations WHERE donation_id = ?", (donation_id,)):
        seed_donation(store, donation_id, collected_at=NOW - timedelta(days=collected_days_ago))
    seed_unit(store, unit_id, donation_id, component_type=component_type,
              blood_group=blood_group, status=status, location_id=location_id,
              collected_at=NOW - timedelta(days=collected_days_ago),
              expires_at=NOW + timedelta(days=expires_in_days))
    if status == "discarded":
        store.execute("UPDATE component_units SET discard_reason = 'bag_damage'"
                      " WHERE unit_id = ?", (unit_id,))
    return unit_id


def seed_issued_unit(store: Store, unit_id: str, *, issued_at: datetime,
                     component_type: str = "red_cells", blood_group: str = "O-",
                     placed_at: str | None = "FRIDGE-1") -> str:
    """One issued unit with order chain and optional prior placement."""
    seed_wastage_unit(store, unit_id, component_type=component_type,
                      blood_group=blood_group, status="issued", location_id=None)
    if placed_at is not None:
        store.execute(
            "INSERT INTO component_movements (movement_id, unit_id, from_location_id,"
            " to_location_id, moved_at, actor, reason) VALUES (?, ?, NULL, ?, ?, ?, '')",
            (f"MOV-{unit_id}", unit_id, placed_at,
             format_datetime(issued_at - timedelta(days=1)), ACTOR))
    if not store.exists("SELECT 1 FROM hospitals WHERE hospital_id = 'H-1'"):
        store.execute("INSERT INTO hospitals (hospital_id, name) VALUES ('H-1', 'General')")
    order, line, allocation, issue = (f"ORD-{unit_id}", f"LINE-{unit_id}",
                                      f"AL-{unit_id}", f"ISS-{unit_id}")
    placed = format_datetime(issued_at - timedelta(hours=2))
    required = format_datetime(issued_at + timedelta(hours=10))
    inserts: list[tuple[str, tuple[object, ...]]] = [
        ("INSERT INTO hospital_orders (order_id, hospital_id, urgency, placed_at,"
         " required_by, placed_by) VALUES (?, 'H-1', 'routine', ?, ?, ?)",
         (order, placed, required, ACTOR)),
        ("INSERT INTO order_lines (line_id, order_id, component_type, patient_group,"
         " patient_ref, quantity, required_by) VALUES (?, ?, ?, ?, 'PAT-1', 1, ?)",
         (line, order, component_type, blood_group, required)),
        ("INSERT INTO allocations (allocation_id, line_id, order_id, unit_id, exact_group,"
         " allocated_at, reservation_expires_at, allocated_by)"
         " VALUES (?, ?, ?, ?, 1, ?, ?, ?)",
         (allocation, line, order, unit_id, placed, required, ACTOR)),
        ("INSERT INTO issues (issue_id, order_id, hospital_id, issued_at, issued_by)"
         " VALUES (?, ?, 'H-1', ?, ?)", (issue, order, format_datetime(issued_at), ACTOR)),
        ("INSERT INTO issue_units (issue_id, allocation_id, unit_id, line_id)"
         " VALUES (?, ?, ?, ?)", (issue, allocation, unit_id, line)),
    ]
    for sql, params in inserts:
        store.execute(sql, params)
    return unit_id
