"""Row mappers shared by the inventory repositories.

Kept apart from the store modules so location, stock, and temperature
persistence all decode ``storage_locations`` and ``component_units``
rows identically.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import datetime

from veinline.blood import BloodGroup, ComponentType
from veinline.components import ComponentStatus
from veinline.locations import LocationKind, LocationStatus, StorageLocation
from veinline.placement import StockUnit
from veinline.timeutil import stored_datetime

LOCATION_COLUMNS = (
    "location_id, name, kind, temp_min_celsius, temp_max_celsius, capacity_units, status, notes"
)
UNIT_COLUMNS = "unit_id, component_type, blood_group, status, volume_ml, expires_at, location_id"
# Statuses that physically occupy shelf space (ComponentStatus.physically_stored).
STORED_STATUSES = ("quarantined", "available", "discarded", "expired")
# Placeholder list only; the status values themselves stay bound parameters.
STORED_PLACEHOLDERS = ", ".join("?" for _ in STORED_STATUSES)


def location_from_row(row: sqlite3.Row) -> StorageLocation:
    return StorageLocation(
        location_id=str(row["location_id"]),
        name=str(row["name"]),
        kind=LocationKind.parse(str(row["kind"])),
        temp_min_celsius=float(row["temp_min_celsius"]),
        temp_max_celsius=float(row["temp_max_celsius"]),
        capacity_units=int(row["capacity_units"]),
        status=LocationStatus.parse(str(row["status"])),
        notes=str(row["notes"]),
    )


def unit_from_row(row: sqlite3.Row) -> StockUnit:
    return StockUnit(
        unit_id=str(row["unit_id"]),
        component_type=ComponentType.parse(str(row["component_type"])),
        blood_group=BloodGroup.parse(str(row["blood_group"])),
        status=ComponentStatus.parse(str(row["status"])),
        volume_ml=int(row["volume_ml"]),
        expires_at=stored_datetime(str(row["expires_at"])),
        location_id=str(row["location_id"]) if row["location_id"] is not None else None,
    )


@dataclass(frozen=True)
class Movement:
    movement_id: str
    unit_id: str
    from_location_id: str | None
    to_location_id: str | None
    moved_at: datetime
    actor: str
    reason: str


def movement_from_row(row: sqlite3.Row) -> Movement:
    return Movement(
        movement_id=str(row["movement_id"]),
        unit_id=str(row["unit_id"]),
        from_location_id=str(row["from_location_id"])
        if row["from_location_id"] is not None
        else None,
        to_location_id=str(row["to_location_id"]) if row["to_location_id"] is not None else None,
        moved_at=stored_datetime(str(row["moved_at"])),
        actor=str(row["actor"]),
        reason=str(row["reason"]),
    )
