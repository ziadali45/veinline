"""Persistence for storage locations and their lifecycle.

Occupancy and capacity counts consider only physically stored unit
statuses; pooled/split units keep their row for traceability but
occupy no shelf space.
"""

from __future__ import annotations

from veinline.errors import ConflictError, NotFoundError
from veinline.inventory_rows import (
    LOCATION_COLUMNS,
    STORED_PLACEHOLDERS,
    STORED_STATUSES,
    location_from_row,
)
from veinline.locations import (
    LocationKind,
    LocationStatus,
    StorageLocation,
    location_transition_refusal,
    validate_location,
)
from veinline.placement import UnitStatus
from veinline.store import Store, require_actor
from veinline.validation import validate_page

_INSERT_LOCATION = (
    "INSERT INTO storage_locations (location_id, name, kind, temp_min_celsius,"
    " temp_max_celsius, capacity_units, status, notes) VALUES (?, ?, ?, ?, ?, ?, ?, ?)"
)


class LocationStore:
    """Storage locations over a shared :class:`Store`."""

    def __init__(self, store: Store) -> None:
        self._store = store

    def create_location(self, location: StorageLocation, *, actor: str) -> StorageLocation:
        creator = require_actor(actor)
        checked = validate_location(location)
        with self._store.transaction():
            if self._store.exists(
                "SELECT 1 FROM storage_locations WHERE location_id = ?", (checked.location_id,)
            ):
                duplicate_msg = f"{checked.location_id} already exists"
                raise ConflictError(duplicate_msg, code="duplicate_location")
            location_params = (
                checked.location_id,
                checked.name,
                checked.kind.value,
                checked.temp_min_celsius,
                checked.temp_max_celsius,
                checked.capacity_units,
                LocationStatus.ACTIVE.value,
                checked.notes,
            )
            self._store.execute(_INSERT_LOCATION, location_params)
            add_detail = (
                f"{checked.kind.value} {checked.temp_min_celsius}.."
                f"{checked.temp_max_celsius} capacity {checked.capacity_units}"
            )
            self._store.audit(
                creator,
                "inventory.location_add",
                "storage_location",
                checked.location_id,
                add_detail,
            )
        return self.get_location(checked.location_id)

    def get_location(self, location_id: str) -> StorageLocation:
        found = self._store.query_one(
            f"SELECT {LOCATION_COLUMNS} FROM storage_locations WHERE location_id = ?",
            (location_id,),
        )
        if found is None:
            raise NotFoundError(f"location {location_id} not found", code="location_not_found")
        return location_from_row(found)

    def list_locations(
        self,
        *,
        kind: LocationKind | None = None,
        status: LocationStatus | None = None,
        limit: int = 100,
        offset: int = 0,
    ) -> tuple[StorageLocation, ...]:
        validate_page(limit, offset)
        kind_value = kind.value if kind else None
        status_value = status.value if status else None
        location_rows = self._store.query(
            f"SELECT {LOCATION_COLUMNS} FROM storage_locations"
            " WHERE (? IS NULL OR kind = ?) AND (? IS NULL OR status = ?)"
            " ORDER BY location_id LIMIT ? OFFSET ?",
            (kind_value, kind_value, status_value, status_value, limit, offset),
        )
        return tuple(location_from_row(row) for row in location_rows)

    def occupancy(self, location_id: str) -> dict[UnitStatus, int]:
        """Physically stored unit counts by status; zero-filled."""
        self.get_location(location_id)
        occupancy_rows = self._store.query(
            "SELECT status, COUNT(*) AS units FROM component_units"
            " WHERE location_id = ? GROUP BY status",
            (location_id,),
        )
        counts = {UnitStatus.parse(str(r["status"])): int(r["units"]) for r in occupancy_rows}
        return {s: counts.get(s, 0) for s in UnitStatus if s.physically_stored}

    def stored_unit_count(self, location_id: str) -> int:
        total = self._store.scalar(
            f"SELECT COUNT(*) FROM component_units WHERE location_id = ?"
            f" AND status IN ({STORED_PLACEHOLDERS})",
            (location_id, *STORED_STATUSES),
        )
        return int(total) if isinstance(total, int) else 0

    def transition_location(
        self, location_id: str, target: LocationStatus, *, actor: str
    ) -> StorageLocation:
        changer = require_actor(actor)
        with self._store.transaction():
            current = self.get_location(location_id)
            refusal = location_transition_refusal(current.status, target)
            if refusal is not None:
                transition_msg = f"{location_id}: {current.status.value} -> {target.value}"
                raise ConflictError(transition_msg, code=refusal)
            if target is LocationStatus.DECOMMISSIONED:
                inside = self.stored_unit_count(location_id)
                if inside > 0:
                    occupied_msg = f"{location_id} holds {inside} unit(s); empty it first"
                    raise ConflictError(occupied_msg, code="location_not_empty")
            status_sql = "UPDATE storage_locations SET status = ? WHERE location_id = ?"
            self._store.execute(status_sql, (target.value, location_id))
            self._store.audit(
                changer,
                "inventory.location_status",
                "storage_location",
                location_id,
                f"{current.status.value} -> {target.value}",
            )
        return self.get_location(location_id)
