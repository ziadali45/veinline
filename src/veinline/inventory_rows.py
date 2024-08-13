"""Shared inventory row shapes: column lists and the Movement record.

Location, stock, and temperature persistence select the same
columns and decode rows through ``veinline.records.from_row``.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

LOCATION_COLUMNS = (
    "location_id, name, kind, temp_min_celsius, temp_max_celsius, capacity_units, status, notes"
)
UNIT_COLUMNS = "unit_id, component_type, blood_group, status, volume_ml, expires_at, location_id"
# Statuses that physically occupy shelf space (ComponentStatus.physically_stored).
STORED_STATUSES = (
    "quarantined",
    "available",
    "reserved",
    "return_quarantine",
    "discarded",
    "expired",
)
# Placeholder list only; the status values themselves stay bound parameters.
STORED_PLACEHOLDERS = ", ".join("?" for _ in STORED_STATUSES)


@dataclass(frozen=True)
class Movement:
    movement_id: str
    unit_id: str
    from_location_id: str | None
    to_location_id: str | None
    moved_at: datetime
    actor: str
    reason: str
